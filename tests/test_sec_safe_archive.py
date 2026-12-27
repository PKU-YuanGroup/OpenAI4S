"""Security regressions in the remote-compute harvest extractor (B6, B12).

``safe_extract_tar``'s contract is all or nothing: an ``out.tar.gz`` from a
remote job is extracted whole inside ``dest``, or refused with
``UnsafeArchiveError`` and ``dest`` left as it was -- the compute manager
catches only that type. A file member followed by a child of it
(``[a, a/b]``), a duplicated name (``[x, x]``), a member that normalises to
the destination itself (``./.``), a name the file system refuses (too long,
not UTF-8 on APFS) and a corrupt or truncated archive each let another
exception out, most of them after ``dest`` had been created.

The oracle is the extraction itself: on success every file member's bytes
are at ``dest/<name>`` inside ``dest`` and nothing else is; on refusal
``dest`` is exactly as before and no staging directory is left.
"""

from __future__ import annotations

import errno
import gzip
import io
import itertools
import os
import tarfile
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.compute import safe_archive
from openai4s.compute.safe_archive import UnsafeArchiveError, safe_extract_tar


def _tgz(members: list[tuple[str, str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(
        fileobj=buf, mode="w:gz", encoding="utf-8", errors="surrogateescape"
    ) as tf:
        for name, kind, data in members:
            info = tarfile.TarInfo(name)
            if kind == "dir":
                info.type = tarfile.DIRTYPE
                tf.addfile(info)
            else:
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _state(dest: Path) -> object:
    if not os.path.lexists(dest):
        return None
    return sorted((str(p.relative_to(dest)), p.is_dir()) for p in dest.rglob("*"))


def _run(tmp: Path, data: bytes, members, *, dest_exists: bool) -> str:
    """Extract and check the contract; return "ok" or "refused"."""
    case = tmp / f"case{len(list(tmp.iterdir()))}"
    case.mkdir()
    archive = case / "out.tar.gz"
    archive.write_bytes(data)
    dest = case / "harvest"
    if dest_exists:
        dest.mkdir()
    before = _state(dest)
    try:
        got = safe_extract_tar(archive, dest)
    except UnsafeArchiveError:
        assert _state(dest) == before, members
        assert sorted(p.name for p in case.iterdir()) == sorted(
            ["out.tar.gz"] + (["harvest"] if dest_exists else [])
        ), members
        return "refused"
    real_dest = os.path.realpath(dest)
    files = [(n, d) for n, k, d in members if k == "file"]
    assert len(got) == len(files), members
    for name, data in files:
        target = os.path.realpath(dest / name)
        assert target.startswith(real_dest + os.sep), (members, name)
        with open(target, "rb") as fh:
            assert fh.read() == data, (members, name)
    on_disk = [p for p in dest.rglob("*") if p.is_file()]
    assert len(on_disk) == len(files), members
    return "ok"


@pytest.mark.parametrize(
    "members",
    [
        [("a", "file", b"1"), ("a/b", "file", b"2")],
        [("x", "file", b"1"), ("x", "file", b"2")],
        [("./.", "file", b"x")],
        [(".//", "file", b"x")],
        [("././.", "file", b"x")],
        [("a/b", "file", b"1"), ("a", "file", b"2")],
        [("d", "dir", b""), ("d", "file", b"2")],
    ],
)
@pytest.mark.parametrize("dest_exists", [False, True])
def test_the_repro_archives_are_refused_and_dest_is_untouched(
    tmp_path, members, dest_exists
):
    assert _run(tmp_path, _tgz(members), members, dest_exists=dest_exists) == (
        "refused"
    )


_NAMES = [
    "a",
    "a/b",
    "A",
    "b",
    "./a",
    "a/",
    "./.",
    "n" * 300,
    "a/b/c",
    "bad\udcffname",
]
_ENTRIES = [(n, k) for n in _NAMES for k in ("file", "dir")]


def test_every_one_and_two_member_archive_keeps_the_contract(tmp_path):
    """Sweep: 10 names (nested, case-folding twins, ``./`` and trailing-slash
    spellings, the destination itself, a 300-byte name, a non-UTF-8 name) x
    {file, dir}: every archive of one or two members, 420 archives, into a
    missing and into an existing empty destination: 840 extractions."""
    outcomes = {"ok": 0, "refused": 0}
    archives = [[e] for e in _ENTRIES] + [
        list(p) for p in itertools.product(_ENTRIES, repeat=2)
    ]
    assert len(archives) == 420
    for index, entries in enumerate(archives):
        members = [(n, k, f"{index}:{i}".encode()) for i, (n, k) in enumerate(entries)]
        data = _tgz(members)
        for dest_exists in (False, True):
            outcomes[_run(tmp_path, data, members, dest_exists=dest_exists)] += 1
    # Not vacuous: plain archives still extract.
    assert outcomes["ok"] > 100 and outcomes["refused"] > 100, outcomes


@given(
    st.lists(
        st.tuples(
            st.sampled_from(_NAMES + ["b/a", "B", "a/B", "./b"]),
            st.sampled_from(["file", "dir"]),
            st.binary(max_size=3),
        ),
        min_size=1,
        max_size=5,
    )
)
def test_any_small_archive_keeps_the_contract(tmp_path_factory, members):
    """Property over archives of up to five members from the same names."""
    tmp = tmp_path_factory.mktemp("arch")
    _run(tmp, _tgz(members), members, dest_exists=bool(len(members) % 2))


def test_a_corrupt_or_truncated_archive_is_refused(tmp_path):
    """Sweep: an empty file, garbage, gzip of garbage, and a good two-member
    archive cut at every 13th byte of its gzip stream and of its tar stream:
    each is refused or, where tar can still read every member it holds,
    extracted with exactly those members' bytes."""
    members = [("a", "file", b"x" * 3000), ("b", "file", b"y" * 3000)]
    good = _tgz(members)
    raw = gzip.decompress(good)
    candidates = [b"", b"not a tar" * 20, gzip.compress(b"garbage" * 50)]
    candidates += [good[:cut] for cut in range(0, len(good), 13)]
    candidates += [gzip.compress(raw[:cut]) for cut in range(0, len(raw), 13)]
    refused = 0
    for data in candidates:
        case = tmp_path / f"c{refused}-{len(list(tmp_path.iterdir()))}"
        case.mkdir()
        (case / "out.tar.gz").write_bytes(data)
        dest = case / "harvest"
        try:
            got = safe_extract_tar(case / "out.tar.gz", dest)
        except UnsafeArchiveError:
            assert not dest.exists()
            assert sorted(p.name for p in case.iterdir()) == ["out.tar.gz"]
            refused += 1
            continue
        wanted = dict((n, d) for n, _, d in members)
        for path in got:
            assert path.read_bytes() == wanted[path.name], len(data)
    assert refused > len(candidates) // 2


@pytest.mark.parametrize("number", [errno.ENOSPC, errno.EDQUOT, errno.EMFILE])
def test_a_full_disk_is_not_taken_for_a_bad_archive(tmp_path, monkeypatch, number):
    """A job whose archive is bad is over for good, and its sandbox may go. This one can
    be extracted as soon as there is room."""
    archive, dest = tmp_path / "out.tar.gz", tmp_path / "harvest"
    archive.write_bytes(_tgz([("a", "file", b"x"), ("d/b", "file", b"y")]))

    def no_room(path, mode="r", **how):
        if path.name == "b":
            raise OSError(number, os.strerror(number), str(path))
        return open(path, mode, **how)

    with monkeypatch.context() as patched:
        patched.setattr(safe_archive, "open", no_room, raising=False)
        with pytest.raises(OSError) as refused:
            safe_extract_tar(archive, dest)

    assert refused.value.errno == number
    assert sorted(tmp_path.iterdir()) == [archive], "nothing half extracted is left"
    assert [p.name for p in safe_extract_tar(archive, dest)] == ["a", "b"]


def test_a_flipped_byte_anywhere_is_refused_or_extracted_inside(tmp_path):
    """Sweep: the same archive with one byte inverted at every 7th offset of
    its gzip stream (CRC, deflate and tar-header damage): refused with
    ``dest`` untouched, or extracted inside ``dest``."""
    good = _tgz([("a", "file", b"x" * 3000), ("d/b", "file", b"y" * 3000)])
    refused = 0
    for offset in range(0, len(good), 7):
        data = bytearray(good)
        data[offset] ^= 0xFF
        case = tmp_path / f"f{offset}"
        case.mkdir()
        (case / "out.tar.gz").write_bytes(bytes(data))
        dest = case / "harvest"
        try:
            got = safe_extract_tar(case / "out.tar.gz", dest)
        except UnsafeArchiveError:
            assert not dest.exists() and len(list(case.iterdir())) == 1, offset
            refused += 1
            continue
        real = os.path.realpath(dest) + os.sep
        assert all(os.path.realpath(p).startswith(real) for p in got), offset
    assert refused > 0
