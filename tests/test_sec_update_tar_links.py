"""`validate_tar` refuses a hard link whose target is itself a link member.

A hard link to a symlink is a second copy of that symlink, and its relative
target is read again from the hard link's own folder. `validate_tar`
modelled `b -> a/b` (hard) with `a/b -> ..` (symbolic) as "wherever `a/b`
leads", which is the archive root, and accepted it; extracted, `b` is a
symlink `..` from the root, the stage's parent, and tarfile then chmods
through it. Nothing extracts a tarball with this gate today (it is
exported for the update path), so the hole was latent. A hard link whose
target, after the links above it are followed, names a link member is now
refused.

Oracle: an archive `validate_tar` accepts, extracted into an empty stage
by tarfile with no filter (as GNU tar would), leaves the folder around the
stage as it was, and every link in the stage resolves inside the stage.
"""

from __future__ import annotations

import io
import itertools
import os
import stat
import tarfile
import tempfile
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.update import UpdateRefusal
from openai4s.update.verify import validate_tar

pytestmark = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")

_NO_FILTER = (
    {"filter": "fully_trusted"} if hasattr(tarfile, "fully_trusted_filter") else {}
)


def _member(name: str, kind: str, target: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    if kind == "dir":
        info.type = tarfile.DIRTYPE
        info.mode = 0o755
    elif kind == "file":
        info.size = len(name)
        info.mode = 0o644
    else:
        info.type = tarfile.SYMTYPE if kind == "sym" else tarfile.LNKTYPE
        info.linkname = target
        info.mode = 0o600
    return info


def _archive(folder: Path, members: list[tuple[str, str, str]]) -> Path:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, kind, target in members:
            info = _member(name, kind, target)
            data = io.BytesIO(name.encode()) if kind == "file" else None
            archive.addfile(info, data)
    path = folder / "payload.tar"
    path.write_bytes(buffer.getvalue())
    return path


def _accepted(path: Path) -> bool:
    try:
        validate_tar(path)
    except UpdateRefusal as refusal:
        assert refusal.code == "archive_member_unsafe"
        return False
    return True


def _confined(path: Path, folder: Path) -> None:
    """Extract into an empty stage; nothing outside it may change."""

    around = folder / "around"
    stage = around / "stage"
    stage.mkdir(parents=True)
    os.chmod(around, 0o750)
    (around / "sentinel").write_bytes(b"outside")
    os.chmod(around / "sentinel", 0o640)
    outside_inode = os.stat(around / "sentinel").st_ino
    try:
        with tarfile.open(path) as archive:
            archive.extractall(stage, **_NO_FILTER)
    except (OSError, KeyError, tarfile.TarError):
        pass  # the extractor refusing is fine; writing outside is not
    assert stat.S_IMODE(os.stat(around).st_mode) == 0o750
    assert stat.S_IMODE(os.stat(around / "sentinel").st_mode) == 0o640
    assert (around / "sentinel").read_bytes() == b"outside"
    assert sorted(os.listdir(around)) == ["sentinel", "stage"]
    root = os.path.realpath(stage)
    for directory, dirnames, filenames in os.walk(stage):
        for name in dirnames + filenames:
            entry = os.path.join(directory, name)
            if os.path.islink(entry):
                real = os.path.realpath(entry)
                assert real == root or real.startswith(root + os.sep), (entry, real)
            elif os.path.isfile(entry):
                assert os.lstat(entry).st_ino != outside_inode, entry


def test_repro_a_hard_link_to_a_symlink_is_refused(tmp_path):
    path = _archive(tmp_path, [("a/b", "sym", ".."), ("b", "hard", "a/b")])

    assert not _accepted(path)
    # The oracle sees why: extracted, it changes the folder around the stage.
    with pytest.raises(AssertionError):
        _confined(path, tmp_path)


_SYMLINKS = [
    (name, "sym", target)
    for name in ("s", "d/s")
    for target in ("..", ".", "f", "d", "../f", "d/f")
]
_HARDLINKS = [
    (name, "hard", target)
    for name in ("h", "d/h")
    for target in ("s", "d/s", "f", "d/f")
]
_BASE = [("d", "dir", ""), ("f", "file", ""), ("d/f", "file", "")]


def test_sweep_one_symlink_and_one_hard_link_over_a_small_tree(tmp_path):
    """12 symlinks x (8 hard links + none) + 8 hard links alone (116 archives):
    every accepted one extracts confined, and every hard link naming a link
    member is refused."""

    runs = refused_hard_to_link = 0
    layouts = [[s] for s in _SYMLINKS]
    layouts += [[s, h] for s, h in itertools.product(_SYMLINKS, _HARDLINKS)]
    layouts += [[h] for h in _HARDLINKS]
    for extra in layouts:
        folder = tmp_path / f"r{runs}"
        folder.mkdir()
        path = _archive(folder, _BASE + extra)
        accepted = _accepted(path)
        links = {name for name, kind, _ in extra if kind == "sym"}
        if any(kind == "hard" and target in links for _, kind, target in extra):
            assert not accepted, extra
            refused_hard_to_link += 1
        if accepted:
            _confined(path, folder)
        runs += 1
    assert runs == 12 + 12 * 8 + 8
    assert refused_hard_to_link == 12 * 2


_NAMES = st.sampled_from(("a", "b", "d/a", "d/b", "d/e/a"))
_TARGETS = st.sampled_from(("..", ".", "a", "b", "d", "d/a", "../a", "e/a", "../d/a"))


@given(
    links=st.lists(
        st.tuples(_NAMES, st.sampled_from(("sym", "hard")), _TARGETS),
        min_size=1,
        max_size=4,
        unique_by=lambda item: item[0],
    )
)
def test_property_an_accepted_archive_extracts_confined(links):
    base = [("d", "dir", ""), ("d/e", "dir", ""), ("f", "file", "")]
    names = {name for name, _, _ in links}
    members = [m for m in base if m[0] not in names] + links
    with tempfile.TemporaryDirectory() as scratch:
        folder = Path(scratch)
        path = _archive(folder, members)
        if _accepted(path):
            _confined(path, folder)
