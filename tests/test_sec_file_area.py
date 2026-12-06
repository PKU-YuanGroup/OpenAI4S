"""Security regressions at the team file area.

B1: whose personal area a path is in was decided from the text of its
segments, so on a case- or normalisation-insensitive volume (the macOS
default) member bob read ``USERS/alice/secret.txt``; an embedded NUL raised
ValueError (HTTP 500). The oracle below is the file system itself: the
``(st_dev, st_ino)`` of the real entry and of each member's directory.

The rule depends on the volume, so the sweep detects whether this one folds
case and asserts the branch it is on; the pure decision is tested on a model
of both volumes.
"""

from __future__ import annotations

import itertools
import os
import unicodedata
from pathlib import Path
from urllib.parse import quote

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.server import file_routes
from openai4s.server.file_area import (
    FileArea,
    FileAreaError,
    is_personal_namespace,
    personal_area_of,
)
from tests.test_team_auth_routes import (  # noqa: F401  (fixture reuse)
    _fast_pbkdf2,
    _get,
    _login,
    _TeamDaemon,
)

MEMBERS = ("alice", "bob", "kate", "jos\u00e9")


def _tree(outer: Path) -> Path:
    root = outer / "area"
    for who in MEMBERS:
        (root / "users" / who).mkdir(parents=True)
        (root / "users" / who / "secret.txt").write_text(who)
    (root / "shared").mkdir()
    (root / "shared" / "f").write_text("shared")
    return root


def _folds_case(directory: Path) -> bool:
    probe = directory / "fold-probe"
    probe.mkdir()
    try:
        return (directory / "FOLD-PROBE").exists()
    finally:
        probe.rmdir()


def _real_owner(path: str, root: Path) -> str | None:
    """Oracle: the member whose directory the real entry is in, by identity."""
    areas = {}
    for who in MEMBERS:
        area = os.stat(root / "users" / who)
        areas[(area.st_dev, area.st_ino)] = who
    real = Path(os.path.realpath(path))
    for ancestor in (real, *real.parents):
        try:
            here = os.stat(ancestor)
        except OSError:
            continue
        owner = areas.get((here.st_dev, here.st_ino))
        if owner is not None:
            return owner
    return None


def _variants(word: str) -> list[str]:
    """Every spelling of `word` a common volume may fold to it."""
    table = {
        "s": ["s", "S", "\u017f"],  # LATIN SMALL LETTER LONG S
        "k": ["k", "K", "\u212a"],  # KELVIN SIGN
        "\u00e9": ["\u00e9", "\u00c9", "e\u0301", "E\u0301"],  # NFC and NFD
    }
    choices = [table.get(ch, [ch, ch.upper()]) for ch in word]
    return sorted({"".join(combo) for combo in itertools.product(*choices)})


def _check(area: FileArea, root: Path, text: str, reader: str, folds: bool) -> None:
    owner = _real_owner(text, root)
    forbidden = owner is not None and owner != reader
    for op in ("resolve_download", "list_dir", "resolve"):
        try:
            result = getattr(area, op)(text, reader=reader)
        except FileAreaError as exc:
            if forbidden:
                assert (exc.status, exc.code) == (404, "path_not_found"), (op, text)
            elif folds and owner == reader and op == "resolve":
                pytest.fail(f"{reader} refused her own area at {text!r}")
            continue
        assert not forbidden, f"{reader} reached {owner}'s area via {op}({text!r})"
        if op == "list_dir" and is_personal_namespace(root, Path(result["path"])):
            assert {e["name"] for e in result["entries"]} <= {reader}, text


def test_bob_cannot_read_alice_through_another_case(tmp_path):
    """The repro: USERS/alice/secret.txt and Users/alice/secret.txt."""
    root = _tree(tmp_path.resolve())
    area = FileArea([root])
    for spelling in ("users", "USERS", "Users", "u\u017fers"):
        target = str(root / spelling / "alice" / "secret.txt")
        with pytest.raises(FileAreaError) as refused:
            area.resolve_download(target, reader="bob")
        assert (refused.value.status, refused.value.code) == (404, "path_not_found")
        if (root / spelling).exists():
            listing = area.list_dir(str(root / spelling), reader="bob")
            assert [e["name"] for e in listing["entries"]] == ["bob"], spelling


def test_every_folded_spelling_of_another_area_is_refused(tmp_path):
    """Sweep: each of the 72 spellings of ``users`` (case, long s) before
    ``alice``, and ``users`` / ``USERS`` before each of the 104 case /
    Kelvin-sign / long-s / NFC-NFD spellings of alice, kate and jos\u00e9 --
    280 pairs, each as the directory and as its ``secret.txt``, for readers
    bob and alice, through download, listing and resolve: 3,360 calls. The
    full cross product is the Hypothesis property below.

    Oracle: `_real_owner`. A path whose real entry is in another member's
    directory is the same 404 as an outside path; on a folding volume the
    reader's own area stays reachable by any spelling that reaches it.
    """
    root = _tree(tmp_path.resolve())
    folds = _folds_case(root)
    area = FileArea([root])
    namespaces = _variants("users")
    names = [n for who in ("alice", "kate", "jos\u00e9") for n in _variants(who)]
    assert (len(namespaces), len(names)) == (72, 104)
    pairs = [(ns, "alice") for ns in namespaces]
    pairs += [(ns, name) for ns in ("users", "USERS") for name in names]
    reached_other = 0
    for ns, name in pairs:
        for tail in ("secret.txt", ""):
            text = str(root / ns / name / tail) if tail else str(root / ns / name)
            if _real_owner(text, root) not in (None, "bob"):
                reached_other += 1
            for reader in ("bob", "alice"):
                _check(area, root, text, reader, folds)
    # Not vacuous: every pair under ``users`` reaches a member's directory
    # on any volume, and on a folding one every pair does.
    exact = sum(1 for ns, name in pairs if ns == "users" and name in MEMBERS)
    assert reached_other == 2 * (len(pairs) if folds else exact)
    for ns in namespaces:
        _check(area, root, str(root / ns), "bob", folds)


_SEGMENT = st.sampled_from(["secret.txt", ".", "..", "", "x", "shared", "f"])


@given(
    ns=st.sampled_from(_variants("users")),
    name=st.sampled_from([n for who in MEMBERS for n in _variants(who)]),
    before=st.lists(_SEGMENT, max_size=2),
    after=st.lists(_SEGMENT, max_size=2),
    reader=st.sampled_from(MEMBERS),
)
def test_no_spelling_reaches_another_members_area(
    tmp_path_factory, ns, name, before, after, reader
):
    """Property over the same spellings with `.`/`..`/shared detours around
    them: whatever a path reaches is another member's area only if every
    operation refuses it."""
    root = _shared_root(tmp_path_factory)
    text = "/".join([str(root), *before, ns, name, *after])
    _check(FileArea([root]), root, text, reader, _folds_case(root))


_ROOTS: dict[str, Path] = {}


def _shared_root(factory) -> Path:
    key = "root"
    if key not in _ROOTS or not _ROOTS[key].exists():
        _ROOTS[key] = _tree(factory.mktemp("fold").resolve())
    return _ROOTS[key]


# --- the pure decision on a model of both volumes --------------------------


class _Volume:
    """A directory tree whose lookup folds case and NFC, or does not."""

    def __init__(self, tree: dict, *, folds: bool) -> None:
        self.folds = folds
        self.ids: dict[tuple[str, ...], tuple[int, int]] = {}
        self.children: dict[tuple[str, ...], list[str]] = {}

        def walk(node: dict, at: tuple[str, ...]) -> None:
            self.ids[at] = (1, len(self.ids) + 1)
            self.children[at] = list(node)
            for child, sub in node.items():
                walk(sub, (*at, child))

        walk(tree, ())

    def _key(self, name: str) -> str:
        if not self.folds:
            return name
        return unicodedata.normalize("NFC", name).casefold()

    def _find(self, parts: tuple[str, ...]) -> tuple[str, ...] | None:
        at: tuple[str, ...] = ()
        for part in parts:
            match = [c for c in self.children[at] if self._key(c) == self._key(part)]
            if not match:
                return None
            at = (*at, match[0])
        return at

    def identity(self, path: Path) -> tuple[int, int] | None:
        found = self._find(path.relative_to("/r").parts)
        return None if found is None else self.ids[found]

    def listing(self, path: Path) -> list[tuple[str, tuple[int, int]]]:
        found = self._find(path.relative_to("/r").parts)
        if found is None:
            return []
        return [(c, self.ids[(*found, c)]) for c in self.children[found]]


_MODEL = {"users": {"alice": {"x": {}}, "bob": {}}, "shared": {"x": {}}}


@pytest.mark.parametrize(
    ("parts", "on_folding", "on_case_sensitive"),
    [
        (("users", "alice", "x"), "alice", "alice"),
        (("USERS", "alice", "x"), "alice", None),
        (("u\u017fers", "alice"), "alice", None),
        (("users", "ALICE", "x"), "alice", "ALICE"),
        (("Users", "Bob"), "bob", None),
        (("shared", "x"), None, None),
        (("users",), None, None),
        (("users", "zed", "x"), "zed", "zed"),
    ],
)
def test_the_decision_on_both_kinds_of_volume(parts, on_folding, on_case_sensitive):
    root = Path("/r")
    for folds, expected in ((True, on_folding), (False, on_case_sensitive)):
        vol = _Volume(_MODEL, folds=folds)
        got = personal_area_of(root, parts, identity=vol.identity, listing=vol.listing)
        assert got == expected, (folds, parts, got)


def test_a_case_sensitive_volumes_own_upper_case_directory_is_shared_space():
    """Two distinct entries, ``users`` and ``USERS``: the second is not the
    namespace, and nothing is refused that the file system keeps apart."""
    model = {"users": {"alice": {}}, "USERS": {"alice": {}}}
    vol = _Volume(model, folds=False)
    root = Path("/r")
    assert (
        personal_area_of(
            root, ("USERS", "alice"), identity=vol.identity, listing=vol.listing
        )
        is None
    )
    assert not is_personal_namespace(root, root / "USERS", identity=vol.identity)
    folded = _Volume({"users": {"alice": {}}}, folds=True)
    assert is_personal_namespace(root, root / "USERS", identity=folded.identity)


# --- malformed paths are a 400 ------------------------------------------------


@pytest.mark.parametrize("tail", ["a\x00b", "x\x00", "\x00"])
def test_a_nul_in_the_path_is_a_400(tmp_path, tail):
    root = _tree(tmp_path.resolve())
    area = FileArea([root])
    for text in (tail, f"{root}/{tail}"):
        for op in ("resolve", "resolve_download", "list_dir"):
            with pytest.raises(FileAreaError) as refused:
                getattr(area, op)(text, reader="bob")
            assert refused.value.status == 400, (op, repr(text))
        with pytest.raises(FileAreaError) as refused:
            area.resolve_upload_target(text, "n.txt", owner="bob")
        assert refused.value.status == 400


@pytest.fixture()
def daemon(tmp_path: Path):
    root = tmp_path / "datasets"
    (root / "users" / "alice").mkdir(parents=True)
    (root / "users" / "alice" / "secret.txt").write_bytes(b"alice-only")
    node = _TeamDaemon(tmp_path / "home", data_roots=[root])
    node.seed_user("alice", "fake-pw-a")
    node.seed_user("bob", "fake-pw-b")
    node.root = root.resolve()
    try:
        yield node
    finally:
        node.close()


def test_over_http_the_folded_spelling_is_404_and_a_nul_is_400(daemon):
    bob = _login(daemon, "bob", "fake-pw-b")
    for spelling in ("USERS", "Users", "u\u017fers"):
        target = quote(str(daemon.root / spelling / "alice" / "secret.txt"))
        status, raw = _get(
            daemon.port, f"/api/v1/files/download?path={target}", cookie=bob
        )
        assert status == 404, (spelling, raw[:200])
        assert b"alice-only" not in raw
    for route in ("/api/v1/files/download?path=", "/api/v1/files?path="):
        status, raw = _get(
            daemon.port, route + quote(f"{daemon.root}/a\x00b"), cookie=bob
        )
        assert status == 400, (route, raw[:200])


def test_the_route_answers_a_refusal_with_its_status(tmp_path):
    """The route maps the typed refusal to its status, not a 500."""
    root = _tree(tmp_path.resolve())
    area = FileArea([root])
    sent: list[tuple[dict, int]] = []

    class _Identity:
        is_admin = False
        role = "member"
        username = "bob"

    class _Handler:
        _team_identity = _Identity()

        def _json(self, payload, status=200):
            sent.append((payload, status))

    file_routes.handle(
        _Handler(), "GET", "/files/download", {"path": ["a\x00b"]}, area, object()
    )
    file_routes.handle(
        _Handler(),
        "GET",
        "/files/download",
        {"path": [str(root / "USERS" / "alice" / "secret.txt")]},
        area,
        object(),
    )
    assert [status for _, status in sent] == [400, 404]


# --- B14: every unresolvable path is the area's own refusal -------------------

_LOOP_TOKENS = ["loop", "ab", "ba", "f", "x", "..", "", "~nosuchuser-openai4s"]


def test_a_symlink_loop_or_unknown_home_is_a_refusal_not_a_500(tmp_path):
    """Sweep: every '/'-join of 1..3 tokens over a self-loop, a two-link
    cycle, a file, a missing name, ``..``, the empty segment and a ``~user``
    with no home directory, rooted and relative: 2 x 584 strings through
    resolve, download, listing and upload. Each returns or raises
    FileAreaError 400/403/404 -- on Python 3.11/3.12 ``Path.resolve`` raises
    RuntimeError on a loop, and ``expanduser`` does on every version."""
    root = (tmp_path / "area").resolve()
    root.mkdir()
    os.symlink("loop", root / "loop")
    os.symlink("ba", root / "ab")
    os.symlink("ab", root / "ba")
    (root / "f").write_text("f")
    area = FileArea([root])
    strings = [
        "/".join(combo)
        for n in (1, 2, 3)
        for combo in itertools.product(_LOOP_TOKENS, repeat=n)
    ]
    assert len(strings) == 584
    refused_home = 0
    for tail in strings:
        for text in (f"{root}/{tail}", tail):
            for op in ("resolve", "resolve_download", "list_dir"):
                try:
                    getattr(area, op)(text, reader="bob")
                except FileAreaError as exc:
                    assert exc.status in (400, 404), (op, text, exc.status)
                    if text.startswith("~") and op == "resolve":
                        assert exc.status == 400, text
                        refused_home += 1
            try:
                area.resolve_upload_target(text, "n.txt", owner="bob")
            except FileAreaError as exc:
                assert exc.status in (400, 403, 404), (text, exc.status)
    assert refused_home == sum(1 for t in strings if t.startswith("~"))


def test_the_route_answers_a_loop_with_a_status(tmp_path):
    root = (tmp_path / "area").resolve()
    root.mkdir()
    os.symlink("loop", root / "loop")
    area = FileArea([root])
    sent: list[int] = []

    class _Handler:
        _team_identity = None

        def _json(self, payload, status=200):
            sent.append(status)

    for raw in (str(root / "loop" / "x"), "~nosuchuser-openai4s/x"):
        for sub in ("/files/download", "/files"):
            file_routes.handle(_Handler(), "GET", sub, {"path": [raw]}, area, None)
    assert len(sent) == 4 and all(status in (400, 404) for status in sent), sent
    assert sent[-2:] == [400, 400]
