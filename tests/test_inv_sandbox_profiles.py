"""Invariants of the kernel sandbox's policy builders, settled by enumeration.

The Seatbelt profile and the bubblewrap masks are built by pure functions of
their inputs and the file tree, so every check here runs those functions over a
finite domain and inspects the text or argument list they return. Two checks
also run the result under the real ``sandbox-exec`` on macOS and are skipped
elsewhere; the text checks run on every platform. Bounds widen with
``OPENAI4S_INV_DEPTH`` (default 0).

| id | class | domain (size) |
|---|---|---|
| SBX-SEATBELT-STRING | P | (a) every string of length <= 3 over 16 symbols (4,369), every code point 1..U+FFFF inside ``a?b`` (65,535; depth 1: all 1,114,111, and length 4) and every string of length <= 2 with NUL inserted at each place (801); (b) macOS only: 276 file names ``f?g`` (every ASCII character but ``/``, every pair over 12 SBPL-special symbols, 6 non-ASCII), each denied by its literal under ``sandbox-exec`` in two disjoint halves |
| SBX-PROFILE-ORDER | P | allow_raw_network {no, yes} x proxy_port {None, 1, 8080, 65535} x 5 read-isolation layouts x 11 deny lists over 3 kinds x 3 places (440 profiles), and 6 malformed deny kinds |
| SBX-READ-ISOLATION-ROOTS | P | over 11 paths of a tree with a symlink alias: workspace (4, one through the alias) x ordered roots of length 1..2 (132) x ordered exceptions of length 0..1 (12), plus one root x 16 ordered exception pairs (7,040 calls; depth 1: exceptions of length 0..2, 70,224) |
| SBX-SECRET-DENY-COVERAGE | P | (a) 5 spellings of OPENAI4S_DATA_DIR x 3 workspace places (15 layouts), every credential file of each instance dir and of HOME (14 or 25 files): covered by a Seatbelt deny and a bubblewrap mask; (b) each of the 14 files alone, and none (15 states): masked, and no mask names a missing path; (c) macOS only: one layout read under ``sandbox-exec`` |
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from openai4s.orchestration.bootstrap import SECRET_FILENAME, STATE_FILENAME
from openai4s.security import sandbox
from openai4s.security.sandbox import (
    KernelReadIsolation,
    SandboxConfigurationError,
)

_DEPTH = int(os.environ.get("OPENAI4S_INV_DEPTH") or 0)

_SEATBELT = sys.platform == "darwin" and shutil.which("sandbox-exec") is not None
_SEATBELT_ONLY = pytest.mark.skipif(
    not _SEATBELT, reason="needs macOS sandbox-exec; the text checks still run"
)


# --------------------------------------------------------------------------
# SBX-SEATBELT-STRING
# --------------------------------------------------------------------------

# The SBPL reader's string literal: a double-quoted run of characters, where a
# backslash starts one of the escapes below and every other character, raw
# control characters and non-ASCII included, stands for itself. The macOS check
# further down holds the real reader to this grammar.
_LITERAL = re.compile(r'"((?:[^"\\]|\\[\\"nrt])*)"')
_ESCAPES = {"\\\\": "\\", '\\"': '"', "\\n": "\n", "\\r": "\r", "\\t": "\t"}


def _read_literal(text: str) -> str:
    match = _LITERAL.fullmatch(text)
    assert match is not None, f"not exactly one string literal: {text!r}"
    return re.sub(r'\\[\\"nrt]', lambda m: _ESCAPES[m.group()], match.group(1))


_SYMBOLS = (
    "\\",
    '"',
    "\n",
    "\r",
    "\t",
    "n",
    "t",
    "a",
    "\x01",
    "\x7f",
    "(",
    ")",
    ";",
    "é",
    "数",
    "\U0001f600",
)


def _strings(alphabet: tuple[str, ...], max_len: int):
    for length in range(max_len + 1):
        for combo in itertools.product(alphabet, repeat=length):
            yield "".join(combo)


def test_seatbelt_string_is_one_literal_that_reads_back_as_its_input():
    """P: ``_seatbelt_string(p)`` is one SBPL literal whose value is ``p``.

    Domain: every string of length <= 3 over the 16 symbols above (4,369),
    every code point 1..U+FFFF between two letters (65,535; at
    ``OPENAI4S_INV_DEPTH>=1`` every code point up to U+10FFFF, and length 4,
    69,905), and every string of length <= 2 over the symbols with NUL put at
    each place (801), which must be refused.
    """

    checked = 0
    for value in _strings(_SYMBOLS, 4 if _DEPTH else 3):
        assert _read_literal(sandbox._seatbelt_string(value)) == value
        checked += 1
    top = 0x110000 if _DEPTH else 0x10000
    for code in range(1, top):
        value = f"a{chr(code)}b"
        assert _read_literal(sandbox._seatbelt_string(value)) == value
        checked += 1
    assert checked == (69_905 if _DEPTH else 4_369) + top - 1

    refused = 0
    for value in _strings(_SYMBOLS, 2):
        for place in range(len(value) + 1):
            with pytest.raises(SandboxConfigurationError):
                sandbox._seatbelt_string(value[:place] + "\x00" + value[place:])
            refused += 1
    assert refused == 1 + 16 * 2 + 256 * 3


def _seatbelt_read(profile: str, paths: list[str]) -> list[str]:
    """Open each path under ``sandbox-exec -p profile``; one outcome per path."""

    reader = (
        "import json, sys\n"
        "out = []\n"
        "for p in json.load(sys.stdin):\n"
        "    try:\n"
        "        open(p, 'rb').close()\n"
        "        out.append('read')\n"
        "    except PermissionError:\n"
        "        out.append('denied')\n"
        "    except OSError as exc:\n"
        "        out.append(f'errno {exc.errno}')\n"
        "print(json.dumps(out))\n"
    )
    done = subprocess.run(
        ["sandbox-exec", "-p", profile, sys.executable, "-I", "-c", reader],
        input=json.dumps(paths),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    outcomes = json.loads(done.stdout)
    assert len(outcomes) == len(paths)
    return outcomes


@_SEATBELT_ONLY
def test_seatbelt_reads_each_literal_as_exactly_its_path(tmp_path):
    """P, macOS only: the real SBPL reader agrees with the grammar above.

    Domain: 276 files named ``f?g`` -- every ASCII character but NUL and ``/``
    (126), every pair over 12 SBPL-special symbols (144), and 6 non-ASCII
    characters -- split into two halves by position. Each half is denied, by
    one literal per file, in its own profile; exactly that half must be
    unreadable, the other half and a canary readable. A literal read as any
    string but its own path leaves its file readable or closes another one.
    """

    base = tmp_path.resolve()
    workspace, temp, names_dir = base / "ws", base / "tmp", base / "names"
    for folder in (workspace, temp, names_dir):
        folder.mkdir()
    specials = ["\\", '"', "\n", "\r", "\t", "n", "r", "t", "(", ")", ";", "#"]
    names = [f"f{chr(code)}g" for code in range(1, 128) if chr(code) != "/"]
    names += [f"f{a}{b}g" for a, b in itertools.product(specials, repeat=2)]
    names += [f"f{c}g" for c in ("é", "数", "\U0001f600", " ")]
    names += ["f﻿g", "f\x85g"]
    names = list(dict.fromkeys(names))
    assert len(names) == 276
    paths = []
    for name in names:
        target = names_dir / name
        target.write_bytes(b"x")
        paths.append(str(target))
    canary = names_dir / "canary"
    canary.write_bytes(b"x")

    for half in (0, 1):
        denied = [path for index, path in enumerate(paths) if index % 2 == half]
        profile = sandbox.build_seatbelt_profile(
            workspace, temp, deny_read=[("literal", path) for path in denied]
        )
        outcomes = _seatbelt_read(profile, [*paths, str(canary)])
        assert outcomes[-1] == "read", "the canary was not readable"
        wrong = [
            (names[index], outcome)
            for index, outcome in enumerate(outcomes[:-1])
            if outcome != ("denied" if index % 2 == half else "read")
        ]
        assert wrong == [], f"half {half}: {wrong[:5]}"


# --------------------------------------------------------------------------
# SBX-PROFILE-ORDER
# --------------------------------------------------------------------------


def _forms(profile: str) -> list[str]:
    """Split a profile into its top-level S-expressions, honouring strings."""

    forms: list[str] = []
    depth, start, index, in_string = 0, 0, 0, False
    while index < len(profile):
        char = profile[index]
        if in_string:
            if char == "\\":
                index += 2
                continue
            if char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "(":
            if depth == 0:
                start = index
            depth += 1
        elif char == ")":
            depth -= 1
            assert depth >= 0, "unbalanced profile"
            if depth == 0:
                forms.append(profile[start : index + 1])
        index += 1
    assert depth == 0 and not in_string, "unbalanced profile"
    return forms


def _head(form: str) -> tuple[str, str]:
    action, operation = form[1:].split(None, 2)[:2]
    return action, operation.rstrip(")")


def _grants_read(form: str) -> bool:
    action, operation = _head(form)
    return action == "allow" and (
        operation == "default" or operation.startswith("file-read")
    )


def _isolation_tree(base: Path) -> dict[str, Path]:
    paths = {
        "team": base / "team",
        "ws": base / "team" / "ws",
        "shared": base / "team" / "shared",
        "users": base / "users",
        "u1": base / "users" / "u1",
        "temp": base / "tmp",
    }
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    return paths


def test_profile_order_network_and_credential_denies_win(tmp_path):
    """P: in every profile the proxy allow is the last network rule, and every
    credential deny comes after every rule that grants a read.

    Domain: allow_raw_network {no, yes} x proxy_port {None, 1, 8080, 65535} x
    5 read-isolation layouts (none; one root; two roots; one root and one
    exception; two roots and two exceptions) x 11 deny lists (none; each of 3
    kinds at 3 places -- outside every root, inside the workspace, inside a
    root beside the workspace; all 9 together) = 440 profiles. Seatbelt is
    last-match-wins, so a rule after the proxy allow, or a read grant after a
    credential deny, would override it. Also: the shared-root deny precedes
    every exception it reopens, and 6 malformed deny kinds are refused.
    """

    paths = _isolation_tree(tmp_path.resolve())
    layouts = [
        None,
        KernelReadIsolation(roots=(paths["team"],)),
        KernelReadIsolation(roots=(paths["team"], paths["users"])),
        KernelReadIsolation(roots=(paths["team"],), allowed_roots=(paths["shared"],)),
        KernelReadIsolation(
            roots=(paths["team"], paths["users"]),
            allowed_roots=(paths["shared"], paths["u1"]),
        ),
    ]
    places = [
        str(tmp_path.resolve() / "outside.key"),
        str(paths["ws"] / ".env"),
        str(paths["shared"] / "token"),
    ]
    singles = [(kind, place) for kind in sandbox._DENY_READ_KINDS for place in places]
    deny_lists: list[list[tuple[str, str]]] = [[], *([entry] for entry in singles)]
    deny_lists.append(singles)
    assert len(deny_lists) == 11

    built = 0
    for raw, port, layout, deny in itertools.product(
        (False, True), (None, 1, 8080, 65535), layouts, deny_lists
    ):
        profile = sandbox.build_seatbelt_profile(
            paths["ws"],
            paths["temp"],
            allow_raw_network=raw,
            deny_read=deny,
            read_isolation=layout,
            proxy_port=port,
        )
        forms = _forms(profile)
        built += 1
        assert forms[:2] == ["(version 1)", "(allow default)"]

        network = [
            (index, form)
            for index, form in enumerate(forms)
            if _head(form)[1].startswith("network")
        ]
        expected = [] if raw else ["(deny network*)"]
        if not raw and port is not None:
            expected.append(f'(allow network-outbound (remote tcp "localhost:{port}"))')
        assert [form for _, form in network] == expected, (raw, port)

        last_grant = max(i for i, form in enumerate(forms) if _grants_read(form))
        credential = [
            f"(deny file-read* ({kind} {sandbox._seatbelt_string(path)}))"
            for kind, path in deny
        ]
        credential += [form for form in sandbox._KEYCHAIN_DENIES if "file-read" in form]
        for form in credential:
            assert forms.count(form) == 1, form
            assert forms.index(form) > last_grant, (layout, deny, form)

        if layout is not None:
            root_deny = next(
                i
                for i, form in enumerate(forms)
                if _head(form) == ("deny", "file-read*") and "(subpath" in form
            )
            reopen = [
                i
                for i, form in enumerate(forms)
                if _head(form)[0] == "allow" and _head(form)[1].startswith("file-read")
            ]
            assert reopen and min(reopen) > root_deny
    assert built == 440

    for kind in ("regex", "Literal", "literal ", "", "path", "subpath*"):
        with pytest.raises(SandboxConfigurationError):
            sandbox.build_seatbelt_profile(
                paths["ws"], paths["temp"], deny_read=[(kind, places[0])]
            )


# --------------------------------------------------------------------------
# SBX-READ-ISOLATION-ROOTS
# --------------------------------------------------------------------------


def _below(child: Path, parent: Path) -> bool:
    return parent in child.parents


def _at_or_below(child: Path, parent: Path) -> bool:
    return child == parent or parent in child.parents


def test_read_isolation_roots_are_minimal_and_exceptions_never_widen(tmp_path):
    """P: ``_workspace_isolation_paths`` returns minimal roots with the
    workspace strictly inside one, and minimal exceptions strictly below a root
    that contain neither the workspace nor a root; it refuses exactly the
    layouts its contract names.

    Domain: a tree ``t/{a/{b/{w/x}, c/e}, d}`` with ``link_a -> a``; 11
    paths (``t``, ``a``, ``a/b``, ``a/b/w``, ``a/b/w/x``, ``a/c``, ``a/c/e``,
    ``d``, ``link_a``, ``link_a/b/w``, a missing ``a/missing``). Workspace in
    {``a/b/w``, ``link_a/b/w``, ``a/b``, ``d``} x every ordered tuple of 1..2
    roots (132) x every ordered tuple of 0..1 exceptions (12), plus one root
    (11) x every ordered pair of exceptions over {``a/c``, ``a/c/e``, ``d``,
    ``a/b/w/x``} (16): 7,040 calls. ``OPENAI4S_INV_DEPTH>=1`` takes every
    ordered tuple of 0..2 exceptions with the 132 root tuples (70,224).

    Refusal is required exactly when a root is not a directory, no root
    strictly contains the workspace, an exception outside every root equals
    or contains a root, an exception inside a root is not a directory, or an
    exception inside a root strictly contains the workspace.
    """

    top = tmp_path.resolve() / "t"
    for rel in ("a/b/w/x", "a/c/e", "d"):
        (top / rel).mkdir(parents=True)
    (top / "link_a").symlink_to(top / "a", target_is_directory=True)
    names = [
        ".",
        "a",
        "a/b",
        "a/b/w",
        "a/b/w/x",
        "a/c",
        "a/c/e",
        "d",
        "link_a",
        "link_a/b/w",
        "a/missing",
    ]
    given = {name: top / name for name in names}
    real = {name: given[name].resolve() for name in names}
    is_dir = {name: real[name].is_dir() for name in names}
    workspaces = ["a/b/w", "link_a/b/w", "a/b", "d"]
    root_tuples = [t for n in (1, 2) for t in itertools.product(names, repeat=n)]
    allowed_tuples = [
        t for n in range(3 if _DEPTH else 2) for t in itertools.product(names, repeat=n)
    ]
    cases = list(itertools.product(workspaces, root_tuples, allowed_tuples))
    if not _DEPTH:
        pairs = list(itertools.product(("a/c", "a/c/e", "d", "a/b/w/x"), repeat=2))
        singles = [(name,) for name in names]
        cases += itertools.product(workspaces, singles, pairs)

    calls = refused = 0
    for ws_name, roots_in, allowed_in in cases:
        ws = real[ws_name]
        roots = [real[name] for name in roots_in]
        inside = [any(_below(real[a], r) for r in roots) for a in allowed_in]
        must_refuse = (
            not all(is_dir[name] for name in roots_in)
            or not any(_below(ws, r) for r in roots)
            or any(
                not ins and any(_at_or_below(r, real[a]) for r in roots)
                for a, ins in zip(allowed_in, inside)
            )
            or any(ins and not is_dir[a] for a, ins in zip(allowed_in, inside))
            or any(ins and _below(ws, real[a]) for a, ins in zip(allowed_in, inside))
        )
        isolation = KernelReadIsolation(
            roots=tuple(given[name] for name in roots_in),
            allowed_roots=tuple(given[name] for name in allowed_in),
        )
        calls += 1
        case = (ws_name, roots_in, allowed_in)
        try:
            result = sandbox._workspace_isolation_paths(given[ws_name], isolation)
        except SandboxConfigurationError:
            assert must_refuse, f"refused a valid layout {case}"
            refused += 1
            continue
        assert not must_refuse, f"accepted {case}"
        assert result is not None
        out_ws, out_roots, out_allowed = result
        assert out_ws == ws
        # Roots: drawn from the input, an antichain, and covering every input.
        assert set(out_roots) <= set(roots), case
        assert len(set(out_roots)) == len(out_roots), case
        for x, y in itertools.permutations(out_roots, 2):
            assert not _at_or_below(x, y), f"{case}: root {x} under {y}"
        for r in roots:
            assert any(_at_or_below(r, o) for o in out_roots), f"{case}: lost {r}"
        assert any(_below(ws, r) for r in out_roots), case
        # Exceptions: from the input, strictly under a root, never containing
        # the workspace or a root, never inside the workspace, an antichain.
        inputs = {real[a] for a in allowed_in}
        assert set(out_allowed) <= inputs, case
        assert len(set(out_allowed)) == len(out_allowed), case
        for a in out_allowed:
            assert any(_below(a, r) for r in out_roots), f"{case}: {a} not under a root"
            assert not _at_or_below(ws, a), f"{case}: {a} contains the workspace"
            assert not _at_or_below(a, ws), f"{case}: {a} is inside the workspace"
            assert not any(_at_or_below(r, a) for r in out_roots), f"{case}: {a}"
        for x, y in itertools.permutations(out_allowed, 2):
            assert not _at_or_below(x, y), f"{case}: exception {x} under {y}"
        # And none is lost: every reopening the input asked for is kept.
        for a in inputs:
            if any(_below(a, r) for r in roots) and not _at_or_below(a, ws):
                assert any(_at_or_below(a, o) for o in out_allowed), f"{case}: {a}"
    assert calls == (70_224 if _DEPTH else 7_040)
    assert 0 < refused < calls


# --------------------------------------------------------------------------
# SBX-SECRET-DENY-COVERAGE
# --------------------------------------------------------------------------


def _instance_credentials(data_dir: Path) -> list[Path]:
    return [
        data_dir / "openai4s.db",
        data_dir / "openai4s.db-wal",
        data_dir / "openai4s.db-shm",
        data_dir / "openai4s.db-journal",
        data_dir / "openai4s.db.v45.bak",
        data_dir / "openai4s.db.pre-upgrade.bak",
        data_dir / "access-token",
        data_dir / "shares" / "s1" / "relay.json",
        data_dir / SECRET_FILENAME,
        data_dir / STATE_FILENAME,
        data_dir / "cluster-workspaces" / "alloc-1" / "credential",
    ]


def _home_credentials(home: Path) -> list[Path]:
    return [home / ".ssh" / "id_ed25519", home / ".netrc", home / ".pgpass"]


def _plant(paths: list[Path]) -> None:
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"secret")


def _denied_by(entries, path: str) -> bool:
    for kind, rule in entries:
        if kind == "literal" and path == rule:
            return True
        if kind == "prefix" and path.startswith(rule):
            return True
        if kind == "subpath" and (path == rule or path.startswith(rule + os.sep)):
            return True
    return False


def _masked_by(masks: list[str], path: str) -> bool:
    files, folders, index = set(), set(), 0
    while index < len(masks):
        if masks[index] == "--tmpfs":
            folders.add(masks[index + 1])
            index += 2
        else:
            assert masks[index : index + 2] == ["--ro-bind", "/dev/null"], masks
            files.add(masks[index + 2])
            index += 3
    return path in files or any(
        path == folder or path.startswith(folder + os.sep) for folder in folders
    )


def _mask_targets(masks: list[str]) -> list[str]:
    targets, index = [], 0
    while index < len(masks):
        step = 2 if masks[index] == "--tmpfs" else 3
        targets.append(masks[index + step - 1])
        index += step
    return targets


def _layouts(base: Path, home: Path):
    """(OPENAI4S_DATA_DIR spelling, the instance dirs it implies, workspace)."""

    data = base / "data"
    link = base / "data-link"
    default = home / ".openai4s"
    spellings = [
        (None, [default]),
        (str(data), [data, default]),
        (str(default), [default]),
        (str(link), [link, default]),
        ("~/alt", [home / "alt", default]),
    ]
    for spelling, dirs in spellings:
        for place in ("outside", "instance", "home"):
            workspace = {
                "outside": base / "ws",
                "instance": dirs[0] / "workspaces" / "s1",
                "home": home / "project",
            }[place]
            yield spelling, dirs, workspace


def test_secret_denies_cover_every_credential_of_both_instances(tmp_path, monkeypatch):
    """P: every credential file of both instance dirs and of HOME is denied by
    a Seatbelt rule and hidden by a bubblewrap mask.

    Domain: OPENAI4S_DATA_DIR in {unset, a dir, the default dir itself, a
    symlink to a dir, ``~/alt``} x workspace in {outside both, an instance's
    ``workspaces/s1``, ``HOME/project``} = 15 layouts; every one of the
    instance credentials (DB and its -wal/-shm/-journal/.v45.bak/
    .pre-upgrade.bak, access-token, a share, the bootstrap secret and state,
    an allocation credential) of each instance dir, and ~/.ssh, ~/.netrc,
    ~/.pgpass, all present (14 or 25 files). Matching follows Seatbelt
    (``literal`` exact, ``prefix`` by string, ``subpath`` by component) on
    real paths, as the kernel sees them.
    """

    base = tmp_path.resolve()
    home = base / "home"
    home.mkdir()
    (base / "data").mkdir()
    (base / "data-link").symlink_to(base / "data", target_is_directory=True)
    monkeypatch.setenv("HOME", str(home))

    layouts = 0
    for spelling, dirs, workspace in _layouts(base, home):
        if spelling is None:
            monkeypatch.delenv("OPENAI4S_DATA_DIR", raising=False)
        else:
            monkeypatch.setenv("OPENAI4S_DATA_DIR", spelling)
        credentials = [p for d in dirs for p in _instance_credentials(d)]
        credentials += _home_credentials(home)
        _plant(credentials)
        workspace.mkdir(parents=True, exist_ok=True)

        entries = sandbox._default_secret_read_denials(workspace)
        masks = sandbox._bwrap_read_masks(entries)
        for credential in credentials:
            seen = os.path.realpath(credential)
            assert _denied_by(entries, seen), (spelling, workspace, credential)
            assert _masked_by(masks, seen), (spelling, workspace, credential)
        for target in _mask_targets(masks):
            assert os.path.lexists(target), target
        layouts += 1
    assert layouts == 15


def test_secret_masks_follow_exactly_the_files_that_exist(tmp_path, monkeypatch):
    """P: with one credential file present at a time, that file is masked and
    no mask names a path that does not exist (bubblewrap cannot mount over a
    missing path and would refuse to start the kernel).

    Domain: OPENAI4S_DATA_DIR a separate dir, workspace outside it; each of
    the 14 credential files (11 instance, 3 HOME) alone present, and none.
    """

    base = tmp_path.resolve()
    home, data, workspace = base / "home", base / "data", base / "ws"
    for folder in (home, data, workspace):
        folder.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(data))
    credentials = _instance_credentials(data) + _home_credentials(home)
    states = [None, *credentials]
    for present in states:
        for credential in credentials:
            if credential.exists():
                credential.unlink()
        if present is not None:
            _plant([present])
        entries = sandbox._default_secret_read_denials(workspace)
        masks = sandbox._bwrap_read_masks(entries)
        for target in _mask_targets(masks):
            assert os.path.lexists(target), (present, target)
        if present is not None:
            assert _masked_by(masks, str(present)), present
    assert len(states) == 15


@_SEATBELT_ONLY
def test_secret_denies_hold_under_sandbox_exec(tmp_path, monkeypatch):
    """P, macOS only: one layout (OPENAI4S_DATA_DIR a separate dir, workspace
    outside it, fake HOME) read under the real profile: all 25 credential
    files are unreadable, and 3 ordinary files beside them stay readable."""

    base = tmp_path.resolve()
    home, data, workspace, temp = (base / n for n in ("home", "data", "ws", "tmp"))
    for folder in (home, data, workspace, temp):
        folder.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(data))
    credentials = (
        _instance_credentials(data)
        + _instance_credentials(home / ".openai4s")
        + _home_credentials(home)
    )
    ordinary = [data / "notes.txt", home / "readme.txt", workspace / "cell.py"]
    _plant(credentials + ordinary)
    profile = sandbox.build_seatbelt_profile(
        workspace,
        temp,
        deny_read=sandbox._default_secret_read_denials(workspace),
    )
    outcomes = _seatbelt_read(profile, [str(p) for p in credentials + ordinary])
    assert outcomes == ["denied"] * len(credentials) + ["read"] * len(ordinary)
