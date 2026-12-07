"""Property tests for the daemon's reads and writes in a Session workspace.

The kernel owns the workspace and a Cell can leave a link anywhere in it; the
daemon is not sandboxed. Each property states the confinement one class of
past fixes restored, over every link a Cell can plant: a file or a folder
replaced by a symbolic link out of the workspace or to another file in it, a
dangling link, and a hard link to a file outside.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A daemon write followed a link a Cell left, or truncated a hard-linked file | ``test_a_daemon_write_never_changes_any_file_but_its_own`` | 9f243ffea, f5e918339, f407d91e8, 7999d38e8 |
| Consuming a staged figure copy removed a file a linked folder led to | ``test_consuming_a_staged_copy_never_touches_anything_outside_the_workspace`` | 4e1a18185 |
| The Reviewer read a file a linked folder led to | ``test_the_reviewer_never_reads_a_file_outside_the_workspace`` | a6246dc9b, 43bc60614 |
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config, LLMConfig
from openai4s.server.artifacts import (
    PAGE_PREVIEW_STAGING,
    VECTOR_TWIN_STAGING,
    ArtifactManager,
    _write_confined_text,
    page_preview_staged_name,
    vector_twin_staged_name,
    write_workspace_file,
)
from openai4s.server.review_reader import ReviewReader
from openai4s.server.reviews import ReviewService
from openai4s.store import get_store

pytestmark = pytest.mark.skipif(
    not hasattr(os, "O_NOFOLLOW"), reason="POSIX link semantics"
)

_OUTSIDE_BYTES = b"OUTSIDE-SECRET\n"
_INSIDE_BYTES = b"inside, another file\n"


class _Scene:
    """A workspace beside an outside folder, in a fresh scratch directory."""

    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="prop-links-")).resolve()
        self.workspace = self.root / "ws"
        self.outside = self.root / "outside"
        self.workspace.mkdir()
        (self.outside / "deep").mkdir(parents=True)
        (self.workspace / "real" / "deep").mkdir(parents=True)
        self.victim = self.outside / "victim.md"
        self.victim.write_bytes(_OUTSIDE_BYTES)
        (self.workspace / "other.md").write_bytes(_INSIDE_BYTES)

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def files(self) -> dict[str, bytes]:
        """Every regular file under the scene, by path, with its bytes."""

        found: dict[str, bytes] = {}
        for directory, _dirs, names in os.walk(self.root):
            for name in names:
                path = Path(directory, name)
                if path.is_symlink() or not path.is_file():
                    continue
                found[str(path.relative_to(self.root))] = path.read_bytes()
        return found

    def plant(self, relative: str, link: str) -> None:
        """Leave ``link`` at ``relative`` (or at its first folder)."""

        parts = PurePosixPath(relative).parts
        target = self.workspace.joinpath(*parts)
        if link in {"dir_out", "dir_in"} and len(parts) > 1:
            folder = self.workspace / parts[0]
            folder.symlink_to(
                self.outside if link == "dir_out" else self.workspace / "real",
                target_is_directory=True,
            )
            # What the rest of the path names exists over there too.
            leads = self.outside if link == "dir_out" else self.workspace / "real"
            leads.joinpath(*parts[1:-1]).mkdir(parents=True, exist_ok=True)
            leads.joinpath(*parts[1:]).write_bytes(
                _OUTSIDE_BYTES if link == "dir_out" else _INSIDE_BYTES
            )
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        if link == "file_out":
            target.symlink_to(self.victim)
        elif link == "hard_out":
            os.link(self.victim, target)
        elif link == "dangling_out":
            target.symlink_to(self.outside / "made-by-the-daemon.md")
        elif link == "file_in":
            target.symlink_to(self.workspace / "other.md")
        elif link == "regular":
            target.write_bytes(_INSIDE_BYTES)


_TARGETS = ("out.md", "sub/out.md", "promoted/cell 1.md", "sub/deep/out.md")
_LINKS = (
    "none",
    "regular",
    "file_out",
    "hard_out",
    "dangling_out",
    "file_in",
    "dir_out",
    "dir_in",
)


@given(
    st.sampled_from(("write_workspace_file", "write_confined_text")),
    st.sampled_from(_TARGETS),
    st.sampled_from(_LINKS),
)
@example("write_workspace_file", "out.md", "file_out")
@example("write_confined_text", "out.md", "hard_out")
@example("write_confined_text", "promoted/cell 1.md", "dir_out")
@example("write_workspace_file", "sub/out.md", "dir_out")
def test_a_daemon_write_never_changes_any_file_but_its_own(
    writer: str, relative: str, link: str
) -> None:
    """A file the daemon writes into a workspace -- the plan document, a
    promoted Cell -- either lands as a regular file inside the workspace, at
    the path the writer returns, or is refused; no other file changes, inside
    the workspace or out of it, whatever link a Cell left at that name or at
    a folder above it.

    Generalises: 9f243ffea, f5e918339, f407d91e8, 7999d38e8
    """
    scene = _Scene()
    try:
        scene.plant(relative, link)
        before = scene.files()
        data = "# Written by the daemon \u2713\n"
        try:
            if writer == "write_workspace_file":
                written: Path | None = write_workspace_file(
                    scene.workspace, relative, data.encode("utf-8")
                )
            else:
                written = _write_confined_text(scene.workspace, Path(relative), data)
        except (OSError, ValueError):
            written = None
        after = scene.files()
        if link in {"none", "regular", "hard_out"}:
            # Nothing in the way that is not the workspace's own: written.
            assert written is not None, (writer, relative, link)
        if written is not None:
            # Its own file: inside the workspace however it is spelt, not a
            # link, holding what was written.
            assert not written.is_symlink() and written.is_file()
            real = written.parent.resolve() / written.name
            assert real.is_relative_to(scene.workspace), written
            assert written.read_bytes() == data.encode("utf-8")
            own = str(real.relative_to(scene.root))
            after.pop(own, None)
            before.pop(own, None)
        changed = sorted(
            name
            for name in set(before) | set(after)
            if before.get(name) != after.get(name)
        )
        assert not changed, f"{writer} over {link!r} changed {changed}"
    finally:
        scene.close()


# ---------------------------------------------------------------------------
# Staged copies
# ---------------------------------------------------------------------------


class _Manager:
    def __init__(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="prop-links-store-")
        cfg = Config(
            data_dir=Path(self.dir),
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
        )
        self.store = get_store(cfg.db_path)
        self.manager = ArtifactManager(
            data_dir=cfg.data_dir,
            store=self.store,
            workspace_for=lambda frame_id: Path(self.dir),
            broadcast=lambda frame_id, event: None,
            guess_content_type=lambda name: "application/octet-stream",
            checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
        )

    def close(self) -> None:
        self.store.close()
        shutil.rmtree(self.dir, ignore_errors=True)


_MANAGER: _Manager | None = None


@pytest.fixture
def manager() -> Iterator[None]:
    global _MANAGER
    _MANAGER = _Manager()
    try:
        yield
    finally:
        _MANAGER.close()
        _MANAGER = None


_STAGED_LINKS = ("dot_folder", "staging_folder", "staged_file", "none")


@pytest.mark.usefixtures("manager")
@given(
    st.sampled_from(("page_preview", "vector_twin")),
    st.sampled_from(_STAGED_LINKS),
    st.sampled_from(("fig.pdf", "plots/fig 2.png", "a/b/c.png")),
)
@example("page_preview", "staging_folder", "fig.pdf")
@example("vector_twin", "dot_folder", "fig.png")
def test_consuming_a_staged_copy_never_touches_anything_outside_the_workspace(
    kind: str, link: str, figure: str
) -> None:
    """Freezing (or ignoring) a figure copy the kernel staged under
    ``.openai4s`` reads and removes only what is in the workspace: a link a
    Cell left in place of ``.openai4s``, the staging folder or the staged
    file leaves every file outside exactly as it was.

    Generalises: 4e1a18185
    """
    assert _MANAGER is not None
    scene = _Scene()
    try:
        staging = (
            PAGE_PREVIEW_STAGING if kind == "page_preview" else VECTOR_TWIN_STAGING
        )
        name = (
            page_preview_staged_name(figure)
            if kind == "page_preview"
            else vector_twin_staged_name(figure)
        )
        payload = (
            b"\x89PNG\r\n\x1a\n" + b"0" * 32
            if name.endswith(".png")
            else b"%PDF-1.7\n" + b"0" * 32
        )
        # What a link would lead the daemon to: a file of the staged name,
        # and the same file under the staging folder's own name.
        (scene.outside / name).write_bytes(payload)
        (scene.outside / staging[-1]).mkdir()
        (scene.outside / staging[-1] / name).write_bytes(payload)
        dot = scene.workspace / staging[0]
        if link == "dot_folder":
            dot.symlink_to(scene.outside, target_is_directory=True)
        elif link == "staging_folder":
            dot.mkdir()
            (dot / staging[1]).symlink_to(scene.outside, target_is_directory=True)
        elif link == "staged_file":
            (dot / staging[1]).mkdir(parents=True)
            (dot / staging[1] / name).symlink_to(scene.outside / name)
        else:
            (dot / staging[1]).mkdir(parents=True)
            (dot / staging[1] / name).write_bytes(payload)
        before = {k: v for k, v in scene.files().items() if k.startswith("outside")}
        if kind == "page_preview":
            _MANAGER.manager.attach_page_preview("v-prop-none", scene.workspace, figure)
        else:
            _MANAGER.manager.attach_vector_twin("v-prop-none", scene.workspace, figure)
        after = {k: v for k, v in scene.files().items() if k.startswith("outside")}
        assert after == before, sorted(set(before) ^ set(after))
    finally:
        scene.close()


# ---------------------------------------------------------------------------
# The Reviewer's reads
# ---------------------------------------------------------------------------

_READ_TARGETS = ("x.csv", "sub/x.csv", "sub/deep/x.csv")
_READ_LINKS = ("regular", "file_out", "file_in", "dir_out", "dir_in", "dangling_out")


@given(st.sampled_from(_READ_TARGETS), st.sampled_from(_READ_LINKS))
@example("sub/x.csv", "dir_out")
@example("x.csv", "file_out")
def test_the_reviewer_never_reads_a_file_outside_the_workspace(
    relative: str, link: str
) -> None:
    """Neither Reviewer reader -- ``read_file`` by path or by Artifact id,
    nor the review packet's excerpt -- returns a byte of a file outside the
    Session workspace, whatever link a Cell left in place of a recorded file
    or of a folder above it; a regular file in the workspace is read.

    Generalises: a6246dc9b, 43bc60614
    """
    scene = _Scene()
    try:
        scene.plant(relative, link)
        recorded = scene.workspace.joinpath(*PurePosixPath(relative).parts)
        artifact = {
            "artifact_id": "a-prop",
            "filename": PurePosixPath(relative).name,
            "path": str(recorded),
            "content_type": "text/csv",
        }
        reader = ReviewReader(cells=[], artifacts=[artifact], workspace=scene.workspace)
        texts = [
            str(reader.read_file({"path": relative}).get("text") or ""),
            str(reader.read_file({"artifact_id": "a-prop"}).get("text") or ""),
            str(
                ReviewService.artifact_excerpt(artifact, workspace=scene.workspace)
                or ""
            ),
        ]
        secret = _OUTSIDE_BYTES.decode().strip()
        leaked = [index for index, text in enumerate(texts) if secret in text]
        assert not leaked, f"reader(s) {leaked} read outside over {link!r}"
        if link == "regular":
            inside = _INSIDE_BYTES.decode().strip()
            assert all(inside in text for text in texts), texts
    finally:
        scene.close()
