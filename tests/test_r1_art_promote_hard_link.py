"""R1-ART-25: promoting a Cell never writes through a name the Cell chose.

`promote_cell` writes ``promoted/cell-<n>-<token>.md`` in the workspace, a
name anyone who knows the Cell id can compute. `_write_confined_text` refused
a symlinked folder or target, then opened the name with ``O_TRUNC`` and
wrote: when the name was a hard link to a file elsewhere, that file was
truncated and overwritten. (Not exploitable as found: under the enforced
kernel sandbox a Cell cannot make that link -- Seatbelt refuses it, a
bubblewrap bind makes it EXDEV -- and an unsandboxed Cell could write the
file directly. The daemon still should not truncate an inode it did not
create.) The text now goes to a new file in the held folder renamed over the
name (`fsprobe.write_file_nofollow`), which replaces the link.

The test makes the hard link itself.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from tests.test_g101_figure_vector_twin import _Harness

_CELL = {
    "producing_cell_id": "cell-77",
    "cell_index": 4,
    "source": "print('promoted text')",
    "stdout": "promoted text",
}


def _promoted_name(harness: _Harness) -> Path:
    token = hashlib.sha1(b"cell-77").hexdigest()[:8]
    return harness.workspace / "promoted" / f"cell-4-{token}.md"


def test_a_hard_linked_name_is_replaced_not_written_through(tmp_path):
    harness = _Harness(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("keep me", encoding="utf-8")
    name = _promoted_name(harness)
    name.parent.mkdir(parents=True)
    os.link(outside, name)

    record = harness.manager.promote_cell(harness.session, _CELL, lambda event: None)

    assert record is not None
    assert outside.read_text(encoding="utf-8") == "keep me"
    assert "print('promoted text')" in name.read_text(encoding="utf-8")
    assert os.stat(name).st_ino != os.stat(outside).st_ino
    assert oct(os.stat(name).st_mode & 0o777) == oct(0o600)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_symlinked_folder_or_target_is_still_refused(tmp_path):
    harness = _Harness(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.symlink(elsewhere, harness.workspace / "promoted")
    assert harness.manager.promote_cell(harness.session, _CELL, lambda e: None) is None
    assert list(elsewhere.iterdir()) == []

    os.unlink(harness.workspace / "promoted")
    name = _promoted_name(harness)
    name.parent.mkdir()
    target = elsewhere / "target.md"
    target.write_text("keep me", encoding="utf-8")
    os.symlink(target, name)
    assert harness.manager.promote_cell(harness.session, _CELL, lambda e: None) is None
    assert target.read_text(encoding="utf-8") == "keep me"
