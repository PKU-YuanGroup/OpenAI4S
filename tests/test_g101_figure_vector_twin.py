"""G-101: an auto-captured figure is saved at 200 dpi and gets a PDF twin.

Auto-capture stored only a 130-dpi PNG, so a delivered figure had no vector
version. Now the capture snippet also writes a PDF, staged in the hidden
`.openai4s/figure-vectors/`, and capture freezes it beside the PNG version's
snapshot as that version's secondary file: still one Artifact, one version.
The versions list says which versions have it, `GET
/artifacts/versions/{id}/vector` serves it, and deleting the session removes
it with the snapshot.
"""

from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import struct
import threading
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.host_dispatch import HostDispatcher
from openai4s.kernel import Kernel
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.server.artifacts import (
    VECTOR_TWIN_STAGING,
    VECTOR_TWIN_SUFFIX,
    ArtifactManager,
)
from openai4s.server.contract import API_ROOT
from openai4s.store import get_store
from tests._ports import bound_gateway_server

_PLOT = (
    "import matplotlib\n" "matplotlib.use('Agg')\n" "import matplotlib.pyplot as plt\n"
)
_PDF = b"%PDF-1.4\n% a tiny stand-in\n%%EOF\n"


def _require_matplotlib() -> None:
    if importlib.util.find_spec("matplotlib") is None:
        pytest.skip("matplotlib is not installed")


def _png_dpi(data: bytes) -> float:
    """The dots per inch a PNG's pHYs chunk records."""
    at = 8
    while at < len(data):
        (length,) = struct.unpack(">I", data[at : at + 4])
        kind = data[at + 4 : at + 8]
        if kind == b"pHYs":
            x, _y, unit = struct.unpack(">IIB", data[at + 8 : at + 17])
            assert unit == 1  # per metre
            return x * 0.0254
        at += 12 + length
    raise AssertionError("no pHYs chunk")


class _Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.cfg = Config(
            data_dir=tmp_path / "data",
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
        )
        self.store = get_store(self.cfg.db_path)
        self.frame_id = self.store.new_frame(
            kind="turn", project_id="default", status="ready"
        )
        self.workspace = self.cfg.data_dir / "agent-workspaces" / self.frame_id
        self.workspace.mkdir(parents=True)
        self.manager = ArtifactManager(
            data_dir=self.cfg.data_dir,
            store=self.store,
            workspace_for=lambda frame_id: self.workspace,
            broadcast=lambda frame_id, event: None,
            guess_content_type=lambda name: (
                "image/png" if name.endswith(".png") else "application/octet-stream"
            ),
            checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        self.session = SimpleNamespace(
            root_frame_id=self.frame_id,
            project_id="default",
            workspace=self.workspace,
        )

    def run(self, kernel, code: str, index: int):
        before = self.manager.snapshot(self.workspace)
        result = kernel.execute(code, cell_id=f"cell-{index}")
        captured = self.manager.capture(
            self.session,
            index,
            f"cell-{index}",
            before,
            lambda event: None,
            language="python",
            run_system_cell=kernel.execute,
            cell_failed=bool(result.get("error")),
        )
        return result, captured


def test_an_auto_captured_figure_is_200_dpi_with_a_pdf_twin(tmp_path):
    _require_matplotlib()
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        result, captured = harness.run(
            kernel,
            _PLOT + "fig, ax = plt.subplots()\nax.plot([0, 1], [0, 1])\n",
            3,
        )

    assert result["error"] is None
    [name] = captured.figures
    assert name.startswith("auto_figures/figure_")
    # One Artifact, one version: the twin is not a second deliverable.
    [artifact] = captured.artifacts
    assert artifact["filename"] == name
    assert artifact["vector_twin"]["format"] == "pdf"
    png = (harness.workspace / name).read_bytes()
    assert round(_png_dpi(png)) == 200
    meta = harness.store.version_meta(artifact["version_id"])
    twin = Path(meta["snapshot_path"] + VECTOR_TWIN_SUFFIX)
    assert twin.read_bytes().startswith(b"%PDF-")
    assert artifact["vector_twin"]["size_bytes"] == twin.stat().st_size
    assert harness.manager.vector_twin_file(meta) == twin
    # The staged copy is gone and was never captured.
    staging = harness.workspace.joinpath(*VECTOR_TWIN_STAGING)
    assert list(staging.glob("*")) == []
    assert [a["filename"] for a in harness.store.list_artifacts({})] == [name]


def test_a_vector_file_the_cell_saved_itself_gets_no_twin(tmp_path):
    """A PNG the Cell saves itself has had a twin since H-21
    (`tests/test_h21_saved_figure_vector_twin.py`); an SVG is already a
    vector file and gets none."""
    _require_matplotlib()
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        _result, captured = harness.run(
            kernel,
            _PLOT + "fig, ax = plt.subplots()\nax.plot([0, 1])\n"
            "fig.savefig('mine.svg')\n",
            4,
        )
    [artifact] = captured.artifacts
    assert artifact["filename"] == "mine.svg"
    assert "vector_twin" not in artifact


def test_a_staged_file_that_is_not_a_pdf_or_a_link_is_refused(tmp_path):
    harness = _Harness(tmp_path)
    target = harness.workspace / "figure_cell1_1.png"
    target.write_bytes(b"\x89PNG\r\n\x1a\n")
    record = harness.manager.register_file(
        harness.session, target, "cell-1", lambda event: None
    )
    staging = harness.workspace.joinpath(*VECTOR_TWIN_STAGING)
    staging.mkdir(parents=True)
    (staging / "figure_cell1_1.pdf").write_bytes(b"not a pdf")
    assert (
        harness.manager.attach_vector_twin(
            record["version_id"], harness.workspace, "figure_cell1_1.png"
        )
        is None
    )
    outside = tmp_path / "secret.pdf"
    outside.write_bytes(_PDF)
    (staging / "figure_cell1_1.pdf").symlink_to(outside)
    assert (
        harness.manager.attach_vector_twin(
            record["version_id"], harness.workspace, "figure_cell1_1.png"
        )
        is None
    )
    assert outside.exists(), "the link target is never touched"
    assert list(staging.glob("*")) == []


class _Live:
    def __init__(self, tmp_path: Path) -> None:
        self.httpd, self.port = bound_gateway_server()
        self.cfg = Config(
            data_dir=tmp_path,
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            host="127.0.0.1",
            port=self.port,
        )
        self.cfg.ensure_dirs()

        class _Hub:
            def broadcast(self, *args, **kwargs):
                return None

            def __getattr__(self, name):
                return lambda *args, **kwargs: None

        self.runner = gateway_mod.SessionRunner(
            self.cfg, _Hub(), start_idle_sweeper=False
        )
        self.httpd.RequestHandlerClass = gateway_mod.make_handler(
            self.cfg, _Hub(), self.runner
        )
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.token = local_auth.load_or_mint(self.cfg.data_dir)
        self.frame_id = self.runner.store.new_frame(
            kind="turn", project_id="default", status="ready"
        )
        self.state = gateway_mod.SessionState(
            self.frame_id, "default", self.runner.workspace_for(self.frame_id)
        )

    def figure(self, name: str, *, twin: bool) -> dict:
        target = self.state.workspace / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\x89PNG\r\n\x1a\n" + name.encode())
        record = self.runner._register_file(
            self.state, target, "cell-1", lambda e: None
        )
        if twin:
            staging = self.state.workspace.joinpath(*VECTOR_TWIN_STAGING)
            staging.mkdir(parents=True, exist_ok=True)
            (staging / (Path(name).stem + ".pdf")).write_bytes(_PDF)
            assert self.runner.artifacts.attach_vector_twin(
                record["version_id"], self.state.workspace, name
            )
        return record

    def fetch(self, path: str):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", path, headers={local_auth.TOKEN_HEADER: self.token})
            response = conn.getresponse()
            return response.status, response.msg, response.read()
        finally:
            conn.close()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        self.runner.close()


def test_the_twin_is_listed_served_and_deleted_with_its_session(tmp_path):
    live = _Live(tmp_path)
    try:
        with_twin = live.figure("figure_cell1_1.png", twin=True)
        without = live.figure("other.png", twin=False)

        status, headers, body = live.fetch(
            f"{API_ROOT}/artifacts/versions/{quote(with_twin['version_id'])}/vector"
        )
        assert status == 200
        assert headers["Content-Type"].startswith("application/pdf")
        assert "figure_cell1_1.pdf" in headers["Content-Disposition"]
        assert body == _PDF

        status, _headers, body = live.fetch(
            f"{API_ROOT}/artifacts/versions/{quote(without['version_id'])}/vector"
        )
        assert status == 404
        assert json.loads(body)["code"] == "vector_twin_unavailable"
        status, _headers, _body = live.fetch(
            f"{API_ROOT}/artifacts/versions/no-such-version/vector"
        )
        assert status == 404

        status, _headers, body = live.fetch(
            f"{API_ROOT}/artifacts/{quote(with_twin['artifact_id'])}/versions"
        )
        [row] = json.loads(body)["versions"]
        assert row["vector_twin"] == {"format": "pdf", "size_bytes": len(_PDF)}
        status, _headers, body = live.fetch(
            f"{API_ROOT}/artifacts/{quote(without['artifact_id'])}/versions"
        )
        assert json.loads(body)["versions"][0]["vector_twin"] is None

        meta = live.runner.store.version_meta(with_twin["version_id"])
        twin = Path(meta["snapshot_path"] + VECTOR_TWIN_SUFFIX)
        assert twin.is_file()
        live.runner.delete_session(live.frame_id)
        assert not twin.exists()
        assert not Path(meta["snapshot_path"]).exists()
    finally:
        live.close()
