"""Path confinement at the file boundaries, settled by enumeration.

Every test here drives the real code over a stated finite domain and checks
each element against an oracle that does not share the code's reasoning --
``os.path.realpath`` for "where does this path really land", an actual
extraction for "what does this archive write". These are proofs on the
domain named, not samples; ``OPENAI4S_INV_DEPTH`` raises the depth bound for
a longer run.

| invariant | class | domain |
|---|---|---|
| FA-RESOLVE-CONFINED | P | paths of <= 3 tokens over 15 tokens (dirs, files, inside/outside/sibling/dangling/chained links, ``.``, ``..``, empty) under 3 prefixes: 10,845 |
| FA-TOTAL | P | the same 10,845 strings: ``resolve`` returns or raises ``FileAreaError``, nothing else |
| FA-PERSONAL-AREA | P | paths of <= 3 tokens over 9 tokens (819) x 2 readers x 3 operations |
| FA-UPLOAD-NAME | P | 8 directories x 14 names x 2 owners over a writable and a read-only root: 224 |
| STATIC-CONFINED | P | ``rel`` of <= 3 tokens over 13 tokens, relative and rooted: 4,758 |
| ARCH-NAME-CONFINED | P | 1,554 member names (<= 3 tokens over 5 tokens x 5 prefixes x 2 suffixes, plus 9 spellings) x 2 destinations, one already holding inside/outside links: 3,108 |
| ARCH-ALL-OR-NOTHING | P | every single-member archive over 26 names x 11 member kinds (286), and every two-member archive holding a refused member (36) |
| UPD-ARCHIVE-CONFINED | P | single-member archives -- tar: 26 names x 27 member kinds (702); zip: 90 names x 6 modes (540) |
"""

from __future__ import annotations

import io
import itertools
import os
import stat
import tarfile
import zipfile
from pathlib import Path

import pytest

from openai4s.compute import safe_archive
from openai4s.compute.safe_archive import UnsafeArchiveError, safe_extract_tar
from openai4s.server import gateway
from openai4s.server.file_area import FileArea, FileAreaError
from openai4s.update import verify
from openai4s.update.verify import UpdateRefusal


def _depth(default: int) -> int:
    """The enumeration depth: ``default``, or more when the env asks for it."""
    return max(default, int(os.environ.get("OPENAI4S_INV_DEPTH") or 0))


def _paths(tokens: list[str], depth: int) -> list[str]:
    """Every '/'-join of 1..depth tokens (repetition allowed)."""
    out: list[str] = []
    for n in range(1, depth + 1):
        out.extend("/".join(combo) for combo in itertools.product(tokens, repeat=n))
    return out


#: Spellings every archive member-name domain carries besides its token joins.
_NAME_SPELLINGS = ["", ".", "./", "./a", "/a", "\\a", "C:a", "a/", "a\\b"]


def _member_names(tokens: list[str], depth: int, *, affixes: bool = True) -> list[str]:
    """Token joins, optionally under each prefix and trailing-slash suffix."""
    out = set(_NAME_SPELLINGS)
    for name in _paths(tokens, depth):
        if not affixes:
            out.add(name)
            continue
        for prefix in ("", "/", "\\", "C:", "./"):
            for suffix in ("", "/"):
                out.add(prefix + name + suffix)
    return sorted(out)


def _inside(path: str, root: Path, *, strictly: bool = False) -> bool:
    real = os.path.realpath(path)
    base = os.path.realpath(root)
    if real == base:
        return not strictly
    return real.startswith(base.rstrip(os.sep) + os.sep)


# --------------------------------------------------------------------------- #
#  FA-RESOLVE-CONFINED: FileArea.resolve stays under a root or refuses
# --------------------------------------------------------------------------- #


def _area_tree(outer: Path) -> Path:
    root = outer / "area"
    (root / "a").mkdir(parents=True)
    (root / "a" / "f").write_text("f")
    (root / "b").write_text("b")
    outside = outer / "outside"
    outside.mkdir()
    (outside / "f").write_text("outside")
    sibling = outer / "area-sibling"
    sibling.mkdir()
    (sibling / "f").write_text("sibling")
    (root / "in_link").symlink_to("a")
    (root / "out_link").symlink_to("../outside")
    (root / "abs_out").symlink_to(outside)
    (root / "sib_link").symlink_to("../area-sibling")
    (root / "chain").symlink_to("in_link")
    (root / "dangling").symlink_to("nowhere")
    return root


_AREA_TOKENS = [
    "a",
    "f",
    "b",
    "in_link",
    "out_link",
    "abs_out",
    "sib_link",
    "chain",
    "dangling",
    ".",
    "..",
    "",
    "area",
    "area-sibling",
    "outside",
]


def test_file_area_resolve_is_confined_and_exact(tmp_path, monkeypatch):
    """FA-RESOLVE-CONFINED, and FA-TOTAL with it, proven on a finite domain.

    Domain: every '/'-join of 1..3 tokens from `_AREA_TOKENS` (15 tokens:
    a directory, files, symlinks to inside / outside / a prefix-named sibling
    / absolute outside / a chain / a dangling target, ``.``, ``..``, the empty
    component, and the names of the neighbouring directories), under three
    prefixes -- the root, its parent, and none (relative to a cwd set to the
    parent): 3 x 3,615 = 10,845 strings.

    Oracle: ``os.path.realpath`` of the client string. ``resolve`` must
    return exactly the strings whose real path is the root or below it, return
    that real path, and refuse every other string with ``FileAreaError``
    (400/404) and nothing else.
    """
    outer = tmp_path.resolve()
    root = _area_tree(outer)
    monkeypatch.chdir(outer)
    area = FileArea([root])
    checked = 0
    for prefix in (str(root) + "/", str(outer) + "/", ""):
        for tail in _paths(_AREA_TOKENS, _depth(3)):
            text = prefix + tail
            should_accept = bool(text.strip()) and _inside(text, root)
            try:
                got = area.resolve(text)
            except FileAreaError as exc:
                assert exc.status in (400, 404), (text, exc.status)
                assert not should_accept, f"refused a path inside the root: {text!r}"
            else:
                assert should_accept, f"accepted {text!r} -> {got}"
                assert got == root or root in got.parents, (text, got)
                assert str(got) == os.path.realpath(text), (text, got)
            checked += 1
    assert checked == 3 * sum(len(_AREA_TOKENS) ** n for n in range(1, _depth(3) + 1))


# --------------------------------------------------------------------------- #
#  FA-PERSONAL-AREA: another member's users/<name>/ is never readable
# --------------------------------------------------------------------------- #


def _personal_tree(outer: Path) -> Path:
    root = outer / "area"
    for who in ("alice", "bob"):
        (root / "users" / who).mkdir(parents=True)
        (root / "users" / who / "f").write_text(who)
    (root / "shared").mkdir()
    (root / "shared" / "f").write_text("shared")
    (root / "shared" / "to_alice").symlink_to("../users/alice")
    (root / "shared" / "to_users").symlink_to("../users")
    return root


_PERSONAL_TOKENS = [
    "users",
    "alice",
    "bob",
    "f",
    "shared",
    "to_alice",
    "to_users",
    ".",
    "..",
]


def _owner_of(real: str, root: Path) -> str | None:
    rel = os.path.relpath(real, os.path.realpath(root))
    parts = [] if rel == "." else rel.split(os.sep)
    if len(parts) >= 2 and parts[0] == "users":
        return parts[1]
    return None


def test_another_members_personal_area_is_never_readable(tmp_path):
    """FA-PERSONAL-AREA, proven on a finite domain.

    Domain: every '/'-join of 1..3 tokens from `_PERSONAL_TOKENS` (9 tokens,
    including links from shared space into ``users/alice`` and ``users``)
    under the root, for readers ``alice`` and ``bob``, through ``resolve``,
    ``resolve_download`` and ``list_dir`` -- 819 strings x 2 x 3; the strings
    whose real path leaves the root are FA-RESOLVE-CONFINED's and skipped.

    Oracle: the real path of the string. Whenever it is ``users/<other>`` or
    below for an ``<other>`` that is not the reader, every operation must
    answer the same 404 as a path outside the roots; a listing of the
    ``users`` directory itself names nobody but the reader.
    """
    outer = tmp_path.resolve()
    root = _personal_tree(outer)
    area = FileArea([root])
    for tail in _paths(_PERSONAL_TOKENS, _depth(3)):
        text = f"{root}/{tail}"
        real = os.path.realpath(text)
        if not _inside(text, root):
            continue
        owner = _owner_of(real, root)
        for reader in ("alice", "bob"):
            forbidden = owner is not None and owner != reader
            for op in ("resolve", "resolve_download", "list_dir"):
                try:
                    result = getattr(area, op)(text, reader=reader)
                except FileAreaError as exc:
                    if forbidden:
                        assert (exc.status, exc.code) == (404, "path_not_found"), (
                            op,
                            text,
                            reader,
                        )
                    continue
                assert not forbidden, f"{reader} reached {real} via {op}({text!r})"
                if op == "list_dir" and Path(result["path"]) == root / "users":
                    names = {entry["name"] for entry in result["entries"]}
                    assert names <= {reader}, (text, reader, names)


# --------------------------------------------------------------------------- #
#  FA-UPLOAD-NAME: an upload lands as one plain name under a writable root
# --------------------------------------------------------------------------- #


_UPLOAD_NAMES = [
    "n",
    "n.txt",
    " n ",
    ".",
    "..",
    "...",
    "",
    "a/b",
    "a\\b",
    "in_link",
    "out_link",
    "file_link",
    "dangling",
    "a",
]


def test_upload_target_is_one_plain_name_in_a_writable_root(tmp_path):
    """FA-UPLOAD-NAME, proven on a finite domain.

    Domain: 8 directories (none, the writable root, a subdirectory, links to
    inside and outside, the read-only root, and two members' personal areas)
    x the 14 names in `_UPLOAD_NAMES` x owner in {None, "alice"}: 224 calls.

    Accepted targets must be ``parent / name.strip()`` with ``parent``
    already fully resolved and inside the writable root (inside
    ``users/alice`` when the owner is alice), the name one component that is
    not ``.``/``..`` and not a symlink. Everything else is a ``FileAreaError``.
    """
    outer = tmp_path.resolve()
    root = outer / "area"
    (root / "a").mkdir(parents=True)
    (root / "a" / "f").write_text("f")
    (root / "users" / "bob").mkdir(parents=True)
    (outer / "outside").mkdir()
    (root / "in_link").symlink_to("a")
    (root / "out_link").symlink_to("../outside")
    (root / "file_link").symlink_to("a/f")
    (root / "dangling").symlink_to("nowhere")
    datasets = outer / "datasets"
    datasets.mkdir()
    area = FileArea([], policies=[(root, True), (datasets, False)])
    directories = [
        "",
        str(root),
        str(root / "a"),
        str(root / "in_link"),
        str(root / "out_link"),
        str(datasets),
        str(root / "users" / "alice"),
        str(root / "users" / "bob"),
    ]
    accepted = 0
    for directory, name, owner in itertools.product(
        directories, _UPLOAD_NAMES, (None, "alice")
    ):
        try:
            target = area.resolve_upload_target(directory, name, owner=owner)
        except FileAreaError as exc:
            assert exc.status in (400, 403, 404), (directory, name, owner)
            continue
        accepted += 1
        parent = target.parent
        assert str(parent) == os.path.realpath(parent), (directory, name, owner)
        assert _inside(str(parent), root), (directory, name, owner, target)
        assert target.name == name.strip() and target.name not in ("", ".", "..")
        assert "/" not in target.name and not os.path.islink(target)
        assert _inside(str(target), root, strictly=True)
        if owner is not None:
            assert _inside(str(parent), root / "users" / owner), (directory, name)
    assert accepted > 0


# --------------------------------------------------------------------------- #
#  STATIC-CONFINED: /static/<rel> serves only regular files inside the tree
# --------------------------------------------------------------------------- #


_STATIC_TOKENS = [
    "index.html",
    "sub",
    "app.js",
    "link_in",
    "link_out",
    "dir_link",
    "abs_link",
    ".",
    "..",
    "",
    "webui-evil",
    "x",
    "secret.txt",
]


def test_static_files_resolve_inside_the_webui_tree(tmp_path, monkeypatch):
    """STATIC-CONFINED, proven on a finite domain.

    Domain: every '/'-join of 1..3 tokens from `_STATIC_TOKENS` (13 tokens:
    files, a subdirectory, links to a file inside, a file outside, a
    directory, an absolute outside file, a prefix-named sibling tree, ``.``,
    ``..``, empty), both as given and with a leading ``/``: 2 x 2,379 =
    4,758 calls of ``_resolve_static_file`` against a stand-in ``WEBUI_DIR``.

    Every answer is ``(path, None)`` with ``path`` a regular file whose
    real path is itself and lies strictly inside the real tree, or
    ``(None, 403|404)``; nothing raises.
    """
    outer = tmp_path.resolve()
    webui = outer / "webui"
    (webui / "sub").mkdir(parents=True)
    (webui / "index.html").write_text("<!doctype html>")
    (webui / "sub" / "app.js").write_text("1")
    (outer / "secret.txt").write_text("secret")
    (outer / "webui-evil").mkdir()
    (outer / "webui-evil" / "x").write_text("evil")
    (webui / "link_in").symlink_to("sub/app.js")
    (webui / "link_out").symlink_to("../secret.txt")
    (webui / "dir_link").symlink_to("sub")
    (webui / "abs_link").symlink_to(outer / "secret.txt")
    monkeypatch.setattr(gateway, "WEBUI_DIR", webui)
    served = 0
    for tail in _paths(_STATIC_TOKENS, _depth(3)):
        for rel in (tail, "/" + tail):
            target, status = gateway._resolve_static_file(rel)
            if status is not None:
                assert target is None and status in (403, 404), (rel, status)
                continue
            served += 1
            assert target is not None and os.path.isfile(target), rel
            assert str(target) == os.path.realpath(target), (rel, target)
            assert _inside(str(target), webui, strictly=True), (rel, target)
    assert served > 0


# --------------------------------------------------------------------------- #
#  ARCH-NAME-CONFINED: an accepted member name resolves inside dest
# --------------------------------------------------------------------------- #


def test_accepted_member_names_resolve_inside_the_destination(tmp_path):
    """ARCH-NAME-CONFINED, proven on a finite domain.

    Domain: every '/'-join of 1..3 tokens from {a, sub, in_l, out_l, ..}
    (155) under 5 prefixes {"", "/", backslash, "C:", "./"} and 2 suffixes
    {"", "/"}, plus the 9 `_NAME_SPELLINGS`: 1,554 names, checked against a
    destination that already holds a directory, a link to it and a link to
    outside (an earlier harvest merged into the same directory), and against
    a fresh destination: 3,108 calls of ``_validate_name``.

    An accepted name must return ``realpath(dest / name)`` and that must lie
    strictly below ``dest``; a refused one raises ``UnsafeArchiveError`` only.
    """
    outer = tmp_path.resolve()
    (outer / "outside").mkdir()
    merged = outer / "merged"
    (merged / "sub").mkdir(parents=True)
    (merged / "in_l").symlink_to("sub")
    (merged / "out_l").symlink_to("../outside")
    fresh = outer / "fresh"
    names = _member_names(["a", "sub", "in_l", "out_l", ".."], _depth(3))
    accepted = 0
    for dest in (merged, fresh):
        for name in names:
            member = tarfile.TarInfo(name)
            try:
                target = safe_archive._validate_name(member, dest)
            except UnsafeArchiveError:
                continue
            accepted += 1
            assert str(target) == os.path.realpath(dest / name), (dest, name)
            assert _inside(str(target), dest, strictly=True), (dest.name, name, target)
    assert accepted > 0


# --------------------------------------------------------------------------- #
#  ARCH-ALL-OR-NOTHING: refusal writes nothing; acceptance extracts the files
# --------------------------------------------------------------------------- #


def _tar_gz(members: list[tuple[str, str, str]]) -> bytes:
    """A gzip tarball of ``(name, kind, link_target)`` members."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, kind, target in members:
            _add_member(tf, name, kind, target)
    return buf.getvalue()


def _add_member(tf: tarfile.TarFile, name: str, kind: str, target: str) -> None:
    info = tarfile.TarInfo(name)
    if kind in ("file", "setuid"):
        data = f"<{name}>".encode()
        info.size = len(data)
        if kind == "setuid":
            info.mode = 0o4755
        tf.addfile(info, io.BytesIO(data))
        return
    info.type = {
        "dir": tarfile.DIRTYPE,
        "sym": tarfile.SYMTYPE,
        "hard": tarfile.LNKTYPE,
        "fifo": tarfile.FIFOTYPE,
        "chr": tarfile.CHRTYPE,
        "blk": tarfile.BLKTYPE,
    }[kind]
    info.linkname = target
    if kind == "dir":
        info.mode = 0o755
    tf.addfile(info)


def _tree(path: Path) -> list[str]:
    return sorted(str(p.relative_to(path)) for p in path.rglob("*"))


def _extract_case(case_dir: Path, members) -> tuple[str, object]:
    archive = case_dir / "out.tar.gz"
    archive.write_bytes(_tar_gz(members))
    dest = case_dir / "harvest"
    try:
        return "ok", safe_extract_tar(archive, dest)
    except UnsafeArchiveError as exc:
        return "refused", exc


_ARCH_NAMES = _member_names(["a", "b", "..", ""], 2, affixes=False)
_ARCH_KINDS = (
    [("file", ""), ("dir", ""), ("fifo", ""), ("chr", ""), ("blk", "")]
    + [("sym", t) for t in ("a", "..", "/etc")]
    + [("hard", t) for t in ("a", "..", "/etc")]
)


def test_single_member_archives_are_refused_whole_or_extracted(tmp_path):
    """ARCH-ALL-OR-NOTHING on single-member archives, proven.

    Domain: every archive with exactly one member: 26 names (1..2 tokens
    over {a, b, .., ""} plus the 9 `_NAME_SPELLINGS`: empty, ``.``, ``./``,
    ``./a``, rooted, backslashed, drive-lettered, trailing-slash) x 11 member
    kinds (file, directory, FIFO, character and block device, and symlink /
    hardlink to ``a``, ``..``, ``/etc``): 286 archives, each extracted into a
    fresh destination.

    Each is either refused with ``UnsafeArchiveError`` and the destination
    never created and nothing else left beside it, or accepted with the
    returned list equal to the file member's real path inside ``dest``,
    holding the member's bytes.
    """
    outer = tmp_path.resolve()
    for index, (name, (kind, target)) in enumerate(
        itertools.product(_ARCH_NAMES, _ARCH_KINDS)
    ):
        case = outer / f"c{index}"
        case.mkdir()
        outcome, value = _extract_case(case, [(name, kind, target)])
        dest = case / "harvest"
        if outcome == "refused":
            assert not dest.exists(), (name, kind, target)
            assert _tree(case) == ["out.tar.gz"], (name, kind, target)
            continue
        assert kind in ("file", "dir"), (name, kind, target)
        assert _tree(case)[0] == "harvest", (name, kind)
        if kind == "dir":
            assert value == [], (name, value)
            continue
        assert isinstance(value, list) and len(value) == 1, (name, value)
        (extracted,) = value
        assert _inside(str(extracted), dest, strictly=True), (name, extracted)
        assert os.path.realpath(extracted) == os.path.realpath(dest / name)
        assert extracted.read_bytes() == f"<{name}>".encode(), name


def test_an_archive_with_any_refused_member_writes_nothing(tmp_path):
    """ARCH-ALL-OR-NOTHING, the refusal half, proven.

    Domain: every two-member archive pairing one of 3 acceptable members
    (file ``a``, file ``b/c``, directory ``d``) with one of 6 refused members
    (symlink, hardlink, FIFO, character device, ``../x``, ``/x``) in either
    order: 36 archives. Each is refused as a whole and the destination is
    never created.
    """
    outer = tmp_path.resolve()
    good = [("a", "file", ""), ("b/c", "file", ""), ("d", "dir", "")]
    bad = [
        ("l", "sym", "a"),
        ("h", "hard", "a"),
        ("p", "fifo", ""),
        ("c", "chr", ""),
        ("../x", "file", ""),
        ("/x", "file", ""),
    ]
    index = 0
    for g, b in itertools.product(good, bad):
        for members in ([g, b], [b, g]):
            case = outer / f"p{index}"
            index += 1
            case.mkdir()
            outcome, _ = _extract_case(case, members)
            assert outcome == "refused", members
            assert _tree(case) == ["out.tar.gz"], members
    assert index == 36


# --------------------------------------------------------------------------- #
#  UPD-ARCHIVE-CONFINED: what validate_tar / validate_zip accept stays inside
# --------------------------------------------------------------------------- #


def _plain_tar(members) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, kind, target in members:
            _add_member(tf, name, kind, target)
    return buf.getvalue()


def _fully_trusted_extract(archive: Path, stage: Path) -> None:
    """Extract with no filter at all: the oracle must not borrow tarfile's."""
    kwargs = (
        {"filter": "fully_trusted"} if hasattr(tarfile, "fully_trusted_filter") else {}
    )
    try:
        with tarfile.open(archive) as tf:
            tf.extractall(stage, **kwargs)
    except (OSError, KeyError, tarfile.TarError):
        pass  # an accepted archive may still fail to extract; escaping is the question


def _check_tar_case(case: Path, members) -> bool:
    archive = case / "payload.tar"
    archive.write_bytes(_plain_tar(members))
    try:
        verify.validate_tar(archive)
    except UpdateRefusal:
        return False
    sandbox = case / "sandbox"
    stage = sandbox / "stage"
    stage.mkdir(parents=True)
    mode_before = stat.S_IMODE(os.stat(sandbox).st_mode)
    _fully_trusted_extract(archive, stage)
    assert os.listdir(sandbox) == ["stage"], ("wrote beside the stage", members)
    assert stat.S_IMODE(os.stat(sandbox).st_mode) == mode_before, members

    def _unreadable(error: OSError) -> None:
        raise error  # a directory the walk cannot read would hide an escape

    for dirpath, dirnames, filenames in os.walk(stage, onerror=_unreadable):
        for entry in dirnames + filenames:
            path = os.path.join(dirpath, entry)
            assert _inside(path, stage), ("escaped", members, path)
    return True


_TAR_TARGETS = ["a", "b", ".", "..", "a/..", "a/b", "a/b/..", "../a", "/a", "", "a\\b"]
_TAR_KINDS = (
    [("file", ""), ("dir", ""), ("setuid", ""), ("fifo", ""), ("chr", "")]
    + [("sym", t) for t in _TAR_TARGETS]
    + [("hard", t) for t in _TAR_TARGETS]
)


def test_validate_tar_accepts_only_archives_that_stay_inside(tmp_path):
    """UPD-ARCHIVE-CONFINED for tar, proven on a finite domain.

    Domain: every single-member tarball over 26 names (1..2 tokens over
    {a, b, .., ""} plus the 9 `_NAME_SPELLINGS`) x 27 kinds (file,
    directory, setuid file, FIFO, character device, and symlink / hardlink to
    each of the 11 `_TAR_TARGETS`): 702 archives.

    Oracle: every archive ``validate_tar`` accepts is extracted with no
    extraction filter into an empty stage; nothing may appear beside the
    stage or change its parent's mode, and every created path (links
    followed) must be the stage or inside it.
    """
    outer = tmp_path.resolve()
    names = _member_names(["a", "b", "..", ""], 2, affixes=False)
    index = 0
    accepted = 0
    for name, (kind, target) in itertools.product(names, _TAR_KINDS):
        case = outer / f"s{index}"
        index += 1
        case.mkdir()
        accepted += _check_tar_case(case, [(name, kind, target)])
    assert index == len(names) * len(_TAR_KINDS)
    assert accepted > 0


_ZIP_MODES = [
    0,
    stat.S_IFREG | 0o644,
    stat.S_IFDIR | 0o755,
    stat.S_IFLNK | 0o777,
    stat.S_IFIFO | 0o644,
    stat.S_IFREG | stat.S_ISUID | 0o755,
]


def test_validate_zip_accepts_only_names_that_stay_inside(tmp_path):
    """UPD-ARCHIVE-CONFINED for zip, proven on a finite domain.

    Domain: 90 names (1..3 tokens over {a, b, .., ""} plus the 9
    `_NAME_SPELLINGS`) x 6 recorded modes (none, regular, directory, symlink,
    FIFO, setuid regular): 540 single-member zips.

    Oracle: an accepted name joined to a stage lexically -- the way a naive
    extractor would -- stays strictly inside it and contains no backslash; the
    recorded mode is none, regular or directory without setuid; and
    ``extract_wheel`` into an empty stage writes nothing beside it.
    """
    outer = tmp_path.resolve()
    names = _member_names(["a", "b", "..", ""], 3, affixes=False)
    stage_name = os.path.join(os.sep, "stage")
    index = 0
    for name, mode in itertools.product(names, _ZIP_MODES):
        case = outer / f"z{index}"
        index += 1
        case.mkdir()
        archive = case / "payload.whl"
        with zipfile.ZipFile(archive, "w") as zf:
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            zf.writestr(info, b"x")
        try:
            verify.validate_zip(archive)
        except UpdateRefusal:
            continue
        joined = os.path.normpath(os.path.join(stage_name, name))
        assert joined.startswith(stage_name + os.sep), (name, joined)
        assert "\\" not in name, name
        assert not (mode & (stat.S_ISUID | stat.S_ISGID)), (name, oct(mode))
        assert stat.S_IFMT(mode) in (0, stat.S_IFREG, stat.S_IFDIR), (name, oct(mode))
        sandbox = case / "sandbox"
        sandbox.mkdir()
        verify.extract_wheel(archive, sandbox / "stage")
        assert os.listdir(sandbox) == ["stage"], name
    assert index == len(names) * len(_ZIP_MODES)


@pytest.mark.parametrize("name", ["a", "a/b", "./a"])
def test_the_enumerations_reach_acceptance(tmp_path, name):
    """Guard against a vacuous domain: plain names do get through every gate."""
    case = tmp_path.resolve()
    assert _check_tar_case(case, [(name, "file", "")])
