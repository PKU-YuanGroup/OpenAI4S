"""R1-ART-18: a file-area upload never lands through a swapped folder.

`POST /files/upload` resolved the upload folder, checked it was inside an
allowlisted root, then created its temporary file with
`tempfile.mkstemp(dir=parent)` and renamed it over `parent/<name>` by path.
In team mode a member's kernel can write `<root>/users/<member>`, so a Cell
process could swap a folder there for a link between that check and the
write, and the daemon (outside the kernel sandbox) then created and
replaced the file of that name wherever the link pointed. The temporary file
is now created, and renamed, inside the upload folder opened below its root
without following a link and held.

How the test forces the interleaving: ``os.open`` is wrapped so the swap
runs inside the call that creates the temporary upload file, just before the
real call; the containment check ran earlier and saw an ordinary folder. The
test asserts the swap ran.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.test_team_auth_routes import _fast_pbkdf2, _login  # noqa: F401
from tests.test_team_files import _upload, daemon  # noqa: F401

pytestmark = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")


def test_an_upload_is_not_written_through_a_swapped_folder(
    daemon, tmp_path: Path, monkeypatch  # noqa: F811
):
    cookie = _login(daemon, "alice", "fake-pw-a")
    sub = daemon.root / "users" / "alice" / "sub"
    sub.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "up.bin").write_bytes(b"keep me")

    fired: list[bool] = []
    real_open = os.open

    def hooked(target, *args, **kwargs):
        if not fired and os.path.basename(os.fspath(target)).startswith(
            ".up.bin.upload-"
        ):
            fired.append(True)
            os.rename(sub, sub.with_name("sub.moved"))
            os.symlink(outside, sub)
        return real_open(target, *args, **kwargs)

    monkeypatch.setattr(os, "open", hooked)
    _upload(daemon, cookie, str(sub), "up.bin", b"uploaded")
    monkeypatch.setattr(os, "open", real_open)

    assert fired, "the swap did not run; the test proves nothing"
    assert (outside / "up.bin").read_bytes() == b"keep me"
    assert sorted(p.name for p in outside.iterdir()) == ["up.bin"]


def test_an_upload_into_a_sub_folder_still_lands(daemon):  # noqa: F811
    cookie = _login(daemon, "alice", "fake-pw-a")
    sub = daemon.root / "users" / "alice" / "sub"
    sub.mkdir(parents=True)

    status, raw = _upload(daemon, cookie, str(sub), "up.bin", b"uploaded")

    assert status == 201, raw[:300]
    assert (sub / "up.bin").read_bytes() == b"uploaded"
    assert [p.name for p in sub.iterdir()] == ["up.bin"]
