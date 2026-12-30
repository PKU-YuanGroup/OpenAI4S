"""An OS boundary around the BYOC provider helper.

The helper was designed to be confined and shipped unconfined. It carries a
self-check (`expect_confined`) and an exit code for failing it (71), and the
host never wrapped it in anything — so `confinement_status()` reported
`enforced: False` and `OPENAI4S_COMPUTE_CONFINEMENT=enforce` refused every op
rather than establishing the boundary it demanded. That was honest, and it was
still a designed-but-not-built boundary.

## What the helper's own probe demands

The check lives in the helper because a boundary the *host* asserts is a claim;
a boundary the confined process verifies from the inside is evidence. On macOS
it probes `listdir($HOME)` and expects `PermissionError`. That is the invariant
this module has to produce.

## Why an unreadable home is not enough on macOS

For three unrelated reasons.

**Another process may read it for the helper.** Docker mounts the home folder for
whoever talks to it. So the profile refuses connections to unix sockets, where
Docker listens, except to the one provider that the host gives Docker to. On Linux
a tmpfs over `/run` hides Docker's default socket.

**The credential is not, in general, a file.** The secret broker stores it in
the login keychain, and `security find-generic-password -w` does not read
`~/Library/Keychains` — it asks *securityd* to, in a process the profile does
not cover. `allow default` left every Mach service that reaches securityd open,
so the file denial the helper verifies from inside was satisfied while the
secret was still one command away, on a helper that has the network by design.
The profile therefore denies the keychain services explicitly, and the self-test
probes that separately from the filesystem invariant, because neither implies
the other.

**And "unreadable" used to mean contents only.** The home denial was written as
`file-read-data`, so `stat()` still answered: a provider shim could walk a list
of guesses and collect the size, mtime, mode and owner of `~/.ssh/id_ed25519`,
`~/.aws/credentials`, `~/.kube/config` — enough to fingerprint the machine and
choose a target, over the network it is allowed by design. The denial is now
`file-read*`, with the interpreter's own path components named back as
`file-read-metadata` literals so the loader can still resolve the binary
(see `traversal_metadata_paths`, and the comment on the deny itself).

That closes the *contents* of a metadata read. It does not close **existence**:
Seatbelt answers a denied path with `EPERM` and a missing one with `ENOENT`, so
a shim can still distinguish "something is here I may not read" from "nothing is
here". SBPL has no way to make a deny lie. Said out loud because a boundary
nobody delimits is one people assume is total.

The same shape a second time, and closer to home: a file's contents are not
only in its data fork. Extended attributes are a separate Seatbelt class,
`file-read-xattr`, and on macOS an xattr routinely *is* the file --
`com.apple.ResourceFork` holds the resource fork, and
`com.apple.metadata:kMDItemWhereFroms` holds the whole document, base64-encoded,
for anything saved from a `data:` URL. Denying `file-read-data` alone therefore
refused a file through `open()` and served the same bytes through `getxattr()`.
The helper's own probe could not have caught this: `listdir` is a data read, so
the invariant it verifies from inside was satisfied the entire time. That is the
recurring lesson of this module -- a check that answers an easier question than
the one it stands in for -- and it is why the host-side test asserts xattrs
separately from data.

That hole was closed by a dedicated `(deny file-read-xattr …)` beside the data
denial, and it stays. The whole-class `file-read*` denial above does subsume it
*at that line* -- but the profile ends with `(allow file-read* …)` over the
interpreter prefixes, the helper package and the stage, and a later whole-class
allow re-opens `getxattr` on everything it names. An operation-specific deny is
not re-opened by it. Measured, because an earlier revision of this change
dropped the line on the strength of a control that probed a file directly under
`$HOME` -- where it genuinely is a no-op -- and so answered an easier question
than the one it stood in for: inside an allow-listed read root, without the line
`getxattr` returns the bytes, with it `EPERM`.

What neither form closes is `listxattr`: attribute *names* are governed by
`file-read-metadata`, so they follow the traversal allowance and remain readable
on the interpreter's own route. That residual is narrower than it was -- names
were readable across the whole home while metadata was -- and it is stated here
because a line that looks like it closes something is worse than no line at all.

## Why the profile is shaped the way it is

The helper is not a kernel cell, and the kernel's profile is wrong for it in
both directions:

* it **must** reach the network — its whole job is calling a provider's REST
  API — where a cell must not;
* it must **not** read the user's home, where a cell legitimately may (science
  reads data files).

So: `allow default`, writes confined to the stage directory, network allowed,
and `$HOME` unreadable — with the specific paths the interpreter needs to run
at all read-allowed again on top, because SBPL is last-match-wins. That
allowance has two parts, and they are not interchangeable: whole `file-read*`
subpaths for the Python installation and the helper's own package tree, and
bare `file-read-metadata` literals for the individual directory components the
loader has to walk to reach them. Allow-listing either is not a hole in the
boundary being built: the boundary is "the user's documents, credentials, ssh
keys and shell history are not readable", and an interpreter that cannot import
itself confines nothing because it never runs.

## Linux, and what "confined" is allowed to mean

The invariant is the **filesystem** one, on both platforms, by owner decision.
The helper's original Linux check was a fresh network namespace, which a helper
whose entire job is calling a provider API cannot have without a host egress
proxy in front of it. Rather than leave Linux unconfined waiting for that,
Linux gets the same boundary macOS has — `--tmpfs $HOME` with the interpreter's
own paths bound back over it — through bubblewrap.

Network isolation is therefore a **separate capability, and it is not enabled**.
That is not a detail to leave implicit: "the helper is confined" is read by most
people as "the helper cannot phone home", so `network_isolated()` exists as its
own question and `confinement_status()` answers it out loud. A boundary nobody
mentions is a boundary people assume.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from openai4s.security.sandbox import _PROCESS_INFO_DENIES, exchange_directories_rule

#: Where the sandbox binary lives on macOS. Probed rather than assumed so a
#: stripped system reports unavailable instead of failing at exec time.
_SEATBELT = "sandbox-exec"

#: The Linux backend. Same filesystem invariant, different mechanism.
_BWRAP = "bwrap"


class ConfinementUnavailable(RuntimeError):
    """No OS boundary can be established for the helper on this host."""


def _quote(value: str | os.PathLike[str]) -> str:
    text = str(value)
    if "\x00" in text:
        raise ConfinementUnavailable("a confined path cannot contain a NUL byte")
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _canonical(path: str | os.PathLike[str]) -> str:
    """The path Seatbelt will actually match against.

    macOS puts temp directories under ``/var/folders/...`` where ``/var`` is a
    symlink to ``/private/var``. The kernel resolves before it evaluates the
    profile, so a rule written with the unresolved path matches nothing — the
    stage directory ends up unwritable and the helper cannot answer at all.
    """
    return os.path.realpath(str(path))


def helper_package_dir() -> str:
    """The confined helper's own package directory — that directory alone.

    This used to be its *parent*, which in a source or editable install is the
    repository root. The home denial was then reopened over everything beneath
    it: an untracked ``.env``, ``.git`` and its objects, unrelated source and
    data — all readable by a provider shim that, by design, also has the
    network. The boundary was "the user's credentials are not reachable", and
    the allowance handed back the file most likely to hold them.

    The parent was on the list because ``__main__.py`` put it on ``sys.path``
    to ``import openai4s_compute_provider``, and a package import lists the
    directory it searches. The entrypoint now loads its own package by file
    location instead, so nothing above this directory has to be readable.
    """
    return str(
        Path(__file__).resolve().parent.parent.parent / "openai4s_compute_provider"
    )


def runtime_read_paths(extra: tuple[str, ...] = ()) -> list[str]:
    """Directories the helper must be able to read to exist as a process.

    The interpreter, its standard library and site-packages, the helper's own
    package directory, and whatever the caller names for the provider shim.
    Anything else under the home directory stays denied — including the tree
    this file lives in.
    """
    candidates = [
        sys.prefix,
        sys.base_prefix,
        helper_package_dir(),
        *extra,
    ]
    seen: list[str] = []
    for candidate in candidates:
        text = str(candidate or "").strip()
        if not text or not Path(text).exists():
            continue
        resolved = _canonical(text)
        if resolved not in seen:
            seen.append(resolved)
    return seen


#: A ceiling on the symlink walk below. A chain longer than this is a loop or a
#: layout pathological enough that no profile will help; either way the walk has
#: to terminate, because the alternative is a daemon that hangs while building a
#: sandbox profile.
_MAX_TRAVERSAL_HOPS = 512


def traversal_metadata_paths(
    read_paths: tuple[str, ...] = (),
    *,
    home: str | os.PathLike[str] | None = None,
    executable: str | None = None,
) -> list[str]:
    """Every path component the loader walks on its way to the interpreter.

    `runtime_read_paths` answers "which trees must be readable", and
    `_canonical` realpaths them — which is right for the trees and wrong for
    the route to them. `execvp` and dyld do not resolve a path in one step;
    they look up each component in turn and follow each symlink they find, and
    a `file-read*` deny over `$HOME` refuses the metadata read that lookup is.
    The failure is total and early: `sandbox-exec: execvp() ... Operation not
    permitted`, before the helper exists to report anything.

    The components that go missing are the ones a resolved path cannot name. A
    uv-managed venv reaches its interpreter as::

        <repo>/.venv/bin/python
          -> ~/.local/share/uv/python/cpython-3.13-macos-aarch64-none/bin/python3.13
          -> ~/.local/share/uv/python/cpython-3.13.13-macos-aarch64-none/bin/python3.13

    where the middle hop is an alias symlink. `sys.base_prefix` reports only the
    last line, so the alias directory the loader actually traverses appears
    nowhere in a profile built from resolved prefixes — which is why allowing
    `file-read*` on the resolved prefix is not enough on its own, verified.

    So this walks it the way the loader does: emit every component of a path,
    and at each component that is a symlink, rewrite the remainder onto the
    link's target and walk that too. Components outside `home` are dropped —
    nothing denies them, and naming them would only widen the profile.

    Seeded from every allowed read root, not just the interpreter. On a host
    where the repository and the interpreter live in different subtrees of
    `$HOME` (a system python3 with a source checkout under `~/src`, say), the
    helper's own package is reached through components no interpreter chain
    passes, and omitting them fails exactly as loudly.

    The walk itself is `_walk_route`, which the Linux builder shares: there the
    same unresolved hops are what the `$HOME` tmpfs hides.
    """
    home_dir = _canonical(home if home is not None else Path.home())
    within = home_dir.rstrip(os.sep) + os.sep
    route = _walk_route(
        [
            str(seed)
            for seed in (
                executable or sys.executable,
                *(read_paths or runtime_read_paths()),
            )
            if seed
        ]
    )
    found = {
        component
        for component in route
        if component == home_dir or component.startswith(within)
    }
    # Sorted, so the profile a given host produces is byte-stable across runs
    # and a diff of two profiles is about the boundary rather than dict order.
    return sorted(found)


def hides(path: str | os.PathLike[str]) -> bool:
    """Whether the way to ``path``, links included, leads through the home folder.

    A helper gets no further there, except in the folders it needs to run.
    """
    way = str(path)
    return bool(traversal_metadata_paths((way,), executable=way))


def _walk_route(seeds: list[str]) -> dict[str, str | None]:
    """Each path component the loader walks from ``seeds``, with its link text.

    The walk `traversal_metadata_paths` describes: every component of a path,
    and at each component that is a symlink, the remainder rewritten onto the
    link's target and walked too, under `_MAX_TRAVERSAL_HOPS`. The value is
    what ``readlink`` returned for a component that is a symlink, and None for
    one that is not. One walker for both builders, so the route Seatbelt names
    as metadata literals and the route bwrap recreates cannot drift apart.
    """
    pending = list(seeds)
    walked: set[str] = set()
    route: dict[str, str | None] = {}
    hops = 0
    while pending and hops < _MAX_TRAVERSAL_HOPS:
        hops += 1
        current = os.path.normpath(pending.pop())
        if current in walked:
            continue
        walked.add(current)
        parts = Path(current).parts
        for depth in range(1, len(parts) + 1):
            component = str(Path(*parts[:depth]))
            try:
                # `readlink` rather than `islink` + `readlink`: one syscall, and
                # no window between the question and the answer. EINVAL (not a
                # symlink) and ENOENT (raced away) are both "nothing to follow".
                text = os.readlink(component)
            except OSError:
                route.setdefault(component, None)
                continue
            route[component] = text
            target = text
            if not os.path.isabs(target):
                target = os.path.join(os.path.dirname(component), target)
            pending.append(os.path.join(target, *parts[depth:]))
    return route


def build_profile(
    stage: str | os.PathLike[str],
    *,
    home: str | os.PathLike[str] | None = None,
    read_paths: tuple[str, ...] = (),
    docker: bool = False,
) -> str:
    """The Seatbelt profile for one helper invocation.

    ``docker`` leaves the way to Docker open, and with it a way past the rest.

    Order is load-bearing — SBPL takes the *last* matching rule — so the home
    denial comes after `allow default`, and the runtime read allowances come
    after the denial. There are two of those, and they are not interchangeable:
    `file-read*` subpaths for the trees the helper reads, and
    `file-read-metadata` literals for the components the loader walks to reach
    them. A subpath where a literal belongs would hand back everything beneath
    `$HOME`'s directories, which is the disclosure the denial exists to end.
    """
    home_dir = _canonical(home if home is not None else Path.home())
    stage_dir = _canonical(stage)
    lines = [
        "(version 1)",
        "(allow default)",
        # Writes: the stage directory is the helper's entire output surface
        # (req.json in, reply.json and sandbox_id out, archives through).
        "(deny file-write*)",
        "(allow file-write*",
        f"    (subpath {_quote(stage_dir)})",
        '    (literal "/dev/null")',
        '    (literal "/dev/zero")',
        '    (literal "/dev/stdout")',
        '    (literal "/dev/stderr"))',
        # Not what is in the stage directory -- that stays open, every job
        # needs it -- but the directory's own entry. A process this helper
        # leaves running (a fork that outlives the `oneshot` invocation, as
        # `create_sandbox` may do before it has an id to return) is confined
        # by the same profile, and the `subpath` allow above let it `rmdir`
        # the stage and put a symlink at the name before the *next*
        # operation's helper -- or the host reading back what this one wrote
        # -- ever looked: the next profile is built from where the path
        # resolves, by then into the user's documents. `literal`, never
        # `subpath`: a deny of `file-write-create` on a subpath would also
        # refuse making the ordinary files inside it, which is most of what
        # a job does there. `tests/test_byoc_confinement_scope.py` tries the
        # swap above under a real `sandbox-exec` profile, and ordinary work
        # inside the directory alongside it.
        # Ordinary submits and harvests are unaffected, since none of them
        # touch the stage's own name.
        f"(deny file-write-unlink file-write-create (literal {_quote(stage_dir)}))",
        # The invariant the helper verifies from inside.
        #
        # `file-read*`, not `file-read-data`. The narrow form was here because
        # denying the whole read class over a home directory also denies the
        # *metadata* reads `execvp` and dyld perform while resolving the
        # interpreter, so `sandbox-exec` dies with "execvp() ... Operation not
        # permitted" before the helper starts. That symptom is real and
        # reproduces on demand. The conclusion drawn from it — that `file-read*`
        # cannot be used here — was wrong, and the comment this replaces said so
        # itself: the blocker is an enumeration problem, and lifting it belongs
        # in a change that can be tested across layouts. This is that change.
        # `traversal_metadata_paths` does the enumeration, including the
        # unresolved symlink hops that a realpath'd allowance cannot describe;
        # allowing `file-read*` on the resolved prefix alone is *not* enough,
        # measured separately from allowing nothing at all.
        #
        # What the widening buys: under `file-read-data` a `stat()` on any
        # guessed path under $HOME succeeded, by design — `~/.ssh/id_ed25519`
        # and `~/.aws/credentials` returned size, mtime, mode and owner to a
        # provider shim that also has the network. Now they raise EPERM.
        # Verified by execution on macOS 26.5.2 (arm64) across five interpreter
        # layouts — a uv-managed venv (symlinked, via the alias above), a
        # `python -m venv` off Homebrew python3.14 whose base prefix is outside
        # $HOME, a conda base install under $HOME, a conda env under it, and the
        # system /usr/bin/python3 (whose prefix is outside $HOME entirely, so the
        # only components under it lead to the helper's own package): under all
        # five the helper starts and imports its package, `os.listdir($HOME)`
        # raises PermissionError — the invariant the helper itself probes for —
        # and `stat(~/.zshrc)` raises PermissionError where it previously
        # returned a stat result. One macOS version, which is the gap in this
        # evidence: the self-test below is what catches a layout or a release
        # this enumeration did not anticipate, and it now probes with the real
        # interpreter precisely so that it can.
        #
        # What it does not buy: existence. A denied path answers EPERM and a
        # missing one ENOENT, so a shim can still tell "something is here I may
        # not read" from "nothing is here". SBPL cannot make a deny lie.
        #
        f"(deny file-read* (subpath {_quote(home_dir)}))",
        # The dedicated xattr deny stays, and the reason is narrower than
        # "belt and braces". `file-read*` does subsume `file-read-xattr` at
        # this line — but the allowance at the bottom of this function is
        # `(allow file-read* …)` over the interpreter prefixes, the helper
        # package and the stage. A later whole-class *allow* re-opens
        # `getxattr` on everything it names; an operation-specific *deny* is
        # not re-opened by it.
        #
        # An earlier revision of this change dropped the line, on the stated
        # grounds that a control had measured it byte-equal. The control probed
        # a file directly under `$HOME`, where it is indeed a no-op. Inside an
        # allow-listed read root it is not:
        #
        #     file with com.apple.review.secret=INSIDE in sys.base_prefix
        #       profile without this line : getxattr -> ALLOWED:INSIDE
        #       profile with    this line : getxattr -> EPERM
        #
        # Those trees' data forks are readable either way, so what this closes
        # is xattr-only content — resource forks, `kMDItemWhereFroms` — on
        # files the helper may already open. Small, but it is the boundary the
        # profile already had, and a measurement that answers an easier
        # question than the one it stands in for is this module's own recurring
        # bug. `tests/test_byoc_confinement_scope.py` now pins it.
        #
        # `listxattr` (attribute *names*, not values) is governed by
        # `file-read-metadata`, not by `file-read-xattr`, so this line does not
        # close it. Names are not contents; that residual is accepted, and it
        # narrows under this change rather than growing — names were readable
        # across the whole home while metadata was, and are now readable only
        # on the interpreter's route.
        f"(deny file-read-xattr (subpath {_quote(home_dir)}))",
        # The keychain is not a file the home denial covers, and this is the
        # hole that denial looked like it closed.
        #
        # `~/Library/Keychains/login.keychain-db` is under $HOME, so a direct
        # read is refused — but nothing reads it directly. `security
        # find-generic-password -a llm/llm_api_key -s openai4s -w` asks
        # *securityd* to read it, and `allow default` left the Mach services
        # that reach securityd wide open. The item is there because
        # `KeychainBackend` put it there through the same `/usr/bin/security`,
        # and the helper deliberately has the network to send it out over.
        # Verified by execution on macOS 26.5: with only the home denial the
        # confined command printed the credential; with these denials it exits
        # 44 and `security list-keychains` fails, while TLS and
        # `ssl.create_default_context()` are unaffected — the trust services
        # (trustd, ocspd) are deliberately not on this list.
        "(deny mach-lookup",
        '    (global-name "com.apple.SecurityServer")',
        '    (global-name "com.apple.securityd")',
        '    (global-name "com.apple.securityd.xpc")',
        '    (global-name "com.apple.security.agent")',
        '    (global-name "com.apple.security.authhost")',
        '    (global-name "com.apple.security.XPCKeychainSandboxCheck")',
        '    (global-name "com.apple.CoreAuthentication.agent")',
        '    (global-name "com.apple.CoreAuthentication.daemon")',
        '    (global-name "com.apple.ctkd.token-client"))',
        # The keychain stores that do *not* live under $HOME, so the home
        # denial says nothing about them. Not `/System/Library/Keychains`,
        # which holds the system root certificates rather than secrets.
        "(deny file-read* file-write*",
        '    (subpath "/Library/Keychains")',
        '    (subpath "/Network/Library/Keychains")',
        '    (subpath "/private/var/db/SystemKey"))',
    ]
    if not docker:
        # Docker listens on a unix socket, and it mounts the home folder for whoever
        # connects. The API of a provider is reached over TCP. Two things are left: where
        # the system asks for the address of a host, and where the helper itself listens.
        lines += [
            "(deny network-outbound (remote unix-socket))",
            '(allow network-outbound (literal "/private/var/run/mDNSResponder")',
            f"    (subpath {_quote(stage_dir)}))",
        ]
    allowed = list(read_paths) or runtime_read_paths()
    # The route to those trees, as distinct from the trees themselves. `literal`
    # and not `subpath`: metadata on `$HOME` must not become metadata on
    # everything under it, which is the disclosure the deny above exists to end.
    # The route to the stage too, for a daemon that keeps its temporary files in
    # `$HOME`: sqlite, tar and `cd` look at each folder on their way.
    traversal = traversal_metadata_paths((*allowed, stage_dir), home=home_dir)
    if traversal:
        entries = [f"    (literal {_quote(path)})" for path in traversal]
        entries[-1] += ")"
        lines.append("(allow file-read-metadata")
        lines.extend(entries)
    if allowed:
        lines.append("(allow file-read*")
        lines.extend(f"    (subpath {_quote(path)})" for path in allowed)
        lines[-1] += ")"
    # What other operations exchange with their helpers, even if the daemon's temporary
    # folder is in one of the trees above. Its own directory comes after that.
    lines.append(exchange_directories_rule("file-read*"))
    lines.append(f"(allow file-read* (subpath {_quote(stage_dir)}))")
    # Other processes' argument and environment blocks. `allow default` let the
    # helper call `sysctl(KERN_PROCARGS2, <daemon pid>)` and read the daemon's
    # exec-time environment -- where an LLM key configured by environment
    # variable or `.env` sits in cleartext -- on a process that has the network
    # by design. The Linux form closes the same read with `--unshare-pid`. The
    # rules are the kernel profile's, imported so the two builders cannot drift;
    # see `sandbox._PROCESS_INFO_DENIES` for why both are needed. They hold only
    # against a reader in a *different session* from its target, which is why
    # `ComputeManager._spawn_helper` starts the helper with
    # `start_new_session=True`: measured on macOS 26.6, a same-session reader
    # recovered the daemon's environment with both rules in place. Last, so no
    # later rule in this profile can re-open them.
    lines.extend(_PROCESS_INFO_DENIES)
    return "\n".join(lines) + "\n"


def build_bwrap_argv(
    argv: list[str],
    stage: str | os.PathLike[str],
    *,
    executable: str,
    home: str | os.PathLike[str] | None = None,
    read_paths: tuple[str, ...] = (),
) -> list[str]:
    """The Linux form of the same filesystem invariant.

    `--tmpfs $HOME` replaces the user's home with an empty filesystem, then the
    interpreter's own paths are bound back on top — bwrap applies mounts in
    order, so a later bind wins over the tmpfs beneath it. The result is the
    macOS profile's shape: the helper's stage is writable, the user's files are
    not there at all, and everything the interpreter needs to run is.

    **And the route to them.** The binds are resolved trees, and nothing
    reaches the interpreter by its resolved path: the loader walks ``argv[0]``
    component by component, and Python's startup walks the unresolved
    ``sys.prefix``, ``sys.base_prefix`` and ``pyvenv.cfg``'s ``home``. A
    uv-managed venv gets there through an alias symlink
    (``cpython-3.13-linux-x86_64-gnu -> cpython-3.13.13-linux-x86_64-gnu``),
    and when that alias lives under ``$HOME`` the tmpfs hides it: bwrap's own
    ``execvp`` fails with ENOENT and exits 1 before the helper exists, so the
    self-test fails, ``auto`` degrades and ``enforce`` refuses. So every
    symlink on that route under the masked home and outside the bound trees is
    recreated with ``--symlink``, carrying the same target text, so a relative
    alias stays relative — after the tmpfs and the binds (`_route_symlinks`,
    over the same walk the Seatbelt profile uses). That changes nothing
    about the boundary: a symlink grants nothing a bind did not, since inside
    the sandbox it resolves only to what is mounted there, and a link whose
    target nothing here shows (it would dangle) is not recreated at all.
    Symlinks outside ``$HOME`` need nothing; the root bind shows them.

    **No `--unshare-net`.** Network isolation is a separate capability with its
    own decision behind it (a helper whose job is calling a provider API cannot
    live in an empty netns without a host egress proxy), so it is deliberately
    not claimed here — and ``confinement_status`` reports it as not isolated
    rather than staying quiet, because a boundary nobody mentions is one people
    assume.
    """
    home_dir = _canonical(home if home is not None else Path.home())
    stage_dir = _canonical(stage)
    wrapped = [
        str(executable),
        "--die-with-parent",
        "--new-session",
        # A private PID namespace. Without it, `--proc /proc` shows the *host*
        # PID namespace, so the shim could traverse `/proc/<daemon-pid>/root` to
        # reach the daemon's files behind the $HOME tmpfs, or read process
        # metadata, and exfiltrate over its allowed network. In its own namespace
        # /proc shows only the sandbox.
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        # The invariant: the user's home is not the user's home in here.
        "--tmpfs",
        home_dir,
        # The whole-root read-only bind exposes host control sockets — Docker,
        # Podman (rootful and rootless), the credential/runtime services — under
        # /run, and a read-only mount does not stop `connect(2)`. The shim could
        # otherwise ask a container service to mount the host home and bypass the
        # tmpfs. An empty tmpfs over /run hides every one of them; a compute
        # helper needs nothing under /run (DNS and CA certs live under /etc).
        # Kept after the $HOME tmpfs so the first `--tmpfs` stays the home mask.
        "--tmpfs",
        "/run",
    ]
    binds = list(read_paths) or runtime_read_paths()
    for path in binds:
        # Bound back *after* the tmpfs so the interpreter can still start; a
        # read-only bind, because nothing here needs to write to them.
        wrapped.extend(["--ro-bind", path, path])
    # The route to those trees, which the home tmpfs hid: after the masks and
    # the binds, so each link lands in the tmpfs and points into a bound tree.
    wrapped.extend(
        _route_symlinks(str(argv[0]) if argv else "", home_dir, [*binds, stage_dir])
    )
    # Masking /run also hid the DNS resolver config: on systemd-resolved and
    # NetworkManager hosts /etc/resolv.conf symlinks to a file under /run, and
    # the helper's entire job is to reach a provider API. Rebind the resolved
    # target back over the tmpfs so name resolution still works, without
    # re-exposing the control sockets. After the /run tmpfs so it wins.
    wrapped.extend(_runtime_dns_rebinds())
    wrapped.extend(["--bind", stage_dir, stage_dir, "--chdir", stage_dir, "--"])
    wrapped.extend(str(part) for part in argv)
    return wrapped


def _within(path: str, root: str) -> bool:
    """Whether ``path`` is ``root`` or lies beneath it, by whole components."""
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _pyvenv_home(prefix: str) -> str | None:
    """The ``home`` a venv's ``pyvenv.cfg`` names, which Python's startup walks.

    It is how the venv was created, so it names the base interpreter's
    directory through an alias where there is one, and it is read before
    ``sys.base_prefix`` is known. Parsed as ``getpath`` parses it: the first
    ``home`` key, case-insensitive, its value stripped.
    """
    try:
        text = Path(prefix, "pyvenv.cfg").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    for line in text.splitlines():
        key, equals, value = line.partition("=")
        if equals and key.strip().lower() == "home":
            return value.strip() or None
    return None


def _route_symlinks(executable: str, home_dir: str, bound: list[str]) -> list[str]:
    """``--symlink`` args that put the interpreter's route back under the tmpfs.

    The route is what the loader and Python's own startup walk: ``executable``
    as the helper is exec'd with it, unresolved, then the unresolved
    ``sys.prefix`` and ``sys.base_prefix`` and the venv's ``pyvenv.cfg`` home.
    A link on it is recreated only where it is the one the kernel will meet,
    and only where recreating it cannot widen anything:

    * under the masked home, because the root bind already shows every link
      outside it;
    * at its physical location (no link above it), because that is where the
      kernel looks it up once the links above it resolve; the same link seen
      through a parent link is skipped, and the walk reaches it physically;
    * not inside a bound tree, whose bind already shows it — and a
      ``--symlink`` there would be a write into that read-only mount;
    * only where it resolves on the host, to something this sandbox shows: a
      bound tree, a directory bwrap creates on the way to one, or a path under
      no mask at all. Anything else would dangle, so it is left out rather
      than anything new being bound to make it resolve.

    The text is ``readlink``'s, unchanged, so a relative link stays relative.
    Sorted, so a given host's argv is byte-stable.
    """
    trees = [_canonical(path) for path in bound]
    masks = (home_dir, "/run")

    def shown(path: str) -> bool:
        if any(_within(path, tree) or _within(tree, path) for tree in trees):
            return True
        return not any(_within(path, mask) for mask in masks)

    seeds = [
        seed
        for seed in (
            executable,
            sys.prefix,
            sys.base_prefix,
            _pyvenv_home(sys.prefix),
        )
        if seed and os.path.isabs(seed)
    ]
    args: list[str] = []
    for link, text in sorted(_walk_route(seeds).items()):
        if text is None or not _within(link, home_dir):
            continue
        parent = os.path.dirname(link)
        if _canonical(parent) != parent:
            continue
        if any(_within(link, tree) for tree in trees):
            continue
        if not os.path.exists(link) or not shown(_canonical(link)):
            continue
        args.extend(["--symlink", text, link])
    return args


def _runtime_dns_rebinds() -> list[str]:
    """`--ro-bind-try` args that keep DNS working after `/run` is masked.

    ``/etc/resolv.conf`` commonly symlinks to ``/run/systemd/resolve/…`` (or a
    NetworkManager path under ``/run``), which the ``/run`` tmpfs hides. Rebind
    the resolved target back; a ``-try`` bind is skipped when the path is absent,
    so on a host whose resolv.conf is a plain file outside ``/run`` this is a
    no-op.
    """
    rebinds: list[str] = []
    try:
        resolved = os.path.realpath("/etc/resolv.conf")
    except OSError:  # pragma: no cover - unreadable /etc
        resolved = ""
    if resolved.startswith("/run/"):
        rebinds.extend(["--ro-bind-try", resolved, resolved])
    return rebinds


def network_isolated() -> bool:
    """Whether the boundary also isolates the network. It does not.

    Stated as its own question rather than folded into `available()`, because
    the two are separate capabilities and conflating them is how "the helper is
    confined" comes to be read as "the helper cannot reach the network".
    """
    return False


#: How long a boundary self-test may take. It starts one process and lists one
#: directory; anything slower is a host problem, not a slow probe.
SELF_TEST_TIMEOUT_S = 30.0

#: The probe's verdicts, so a failure names which invariant broke rather than
#: reporting a bare exit code as "no filesystem boundary". Deliberately not 1
#: or 2: `sandbox-exec` failing to compile or apply the profile exits with
#: small codes of its own, and so do `bwrap` and an interpreter that fails to
#: start, and a verdict must not be confused with the probe never having run.
_PROBE_HOME_READABLE = 81
_PROBE_KEYCHAIN_REACHABLE = 82
_PROBE_FAILURES = {
    _PROBE_HOME_READABLE: (
        "the user's home directory is still readable from inside it"
    ),
    _PROBE_KEYCHAIN_REACHABLE: (
        "the user's keychain is still reachable from inside it (securityd "
        "answered), so a provider shim could read stored credentials and send "
        "them out over the network the helper is allowed"
    ),
}

#: Cached self-test verdicts, keyed by everything that could change the answer.
_SELF_TEST: dict[tuple, tuple[bool, str]] = {}
_SELF_TEST_LOCK = threading.Lock()


def _self_test_key(executable: str) -> tuple:
    """Everything a cached verdict is only valid for.

    The backend binary and the interpreter the probe runs under, each with its
    mtime (an upgrade or a replacement changes the answer), the home the
    boundary is built around, and the platform. The interpreter is the one its
    links lead to now: a venv re-pointed at another keeps its path. A verdict
    cached across a configuration change would be exactly the stale confidence
    this self-test exists to remove.
    """

    def stamp(path: str) -> int:
        try:
            return os.stat(path).st_mtime_ns
        except OSError:
            return 0

    return (
        sys.platform,
        executable,
        stamp(executable),
        _canonical(sys.executable),
        stamp(sys.executable),
        _canonical(Path.home()),
    )


def _probe_argv(executable: str, stage: str, home: str) -> list[str]:
    """A bounded command that only passes if the boundary really applied.

    Not "did the backend exit 0" — a bwrap that cannot unshare, or a Seatbelt
    profile that failed to compile, can still run a command. The test is the
    filesystem invariant itself, plus — on macOS — the keychain one, which the
    filesystem invariant does not imply: the secret is read *by securityd*, so
    an unreadable keychain file proves nothing on its own.

    On Linux the invariant is *mount identity*, not emptiness. ``build_bwrap_argv``
    binds the interpreter's own runtime paths back over the home tmpfs, and on a
    user install those paths live under ``$HOME`` — so the tmpfs is legitimately
    non-empty, and an emptiness check would report a working boundary as broken,
    which makes ``enforce`` reject BYOC and ``auto`` degrade to unconfined. So it
    compares the home's device id inside the sandbox against the host's real
    one, exactly as the resident helper does: a different device means the tmpfs
    is in place. On macOS the home is denied outright, so the read must fail.

    Both are asked by ``sys.executable -I``, which is what the helper is launched
    with, so an interpreter that cannot start in there fails the probe too.
    """
    if sys.platform.startswith("linux"):
        try:
            host_dev = str(os.stat(home).st_dev)
        except OSError:
            host_dev = ""
        # An inside device that differs from the host's is the tmpfs. Asked by
        # the interpreter and not by `/bin/sh`, for the reason the macOS probe
        # below gives. The shell answered "active" for an interpreter that bwrap
        # could not exec, and bwrap's exit 1 is not the 71 that says nothing
        # ran: `auto` did not degrade, `enforce` did not refuse, and the op was
        # recorded as `unknown_state`.
        script = (
            "import os, sys\n"
            f"replaced = str(os.stat({home!r}).st_dev) != {host_dev!r}\n"
            f"sys.exit(0 if replaced else {_PROBE_HOME_READABLE})\n"
        )
        return build_bwrap_argv(
            [sys.executable, "-I", "-c", script],
            stage,
            executable=executable,
            home=home,
        )
    # Two invariants on macOS, because the home denial only covers one of them.
    # `security list-keychains` succeeding means securityd is reachable, and a
    # reachable securityd will read the login keychain on the helper's behalf
    # however unreadable the file itself is. The check is one-directional on
    # purpose: only *success* fails the probe, so a host where `security` is
    # missing or unrunnable is not reported as unconfined for that reason.
    #
    # Distinct exit codes, because "the boundary did not hold" is not a useful
    # thing to tell someone who then has to work out which half of it.
    #
    # Run under `sys.executable`, not `/bin/sh`. The shell lives outside `$HOME`
    # and starts under any profile this module can emit, so a shell probe passed
    # on hosts where the *interpreter* could not start — and the interpreter is
    # what the helper is actually launched with. That made the one failure mode
    # of the metadata enumeration (a component not named, on a layout not
    # tested) invisible to the check whose job is to catch it: `auto` would
    # report an active boundary and the op would then die at exec. Probing with
    # the real interpreter turns that into a self-test failure, which `auto`
    # degrades on visibly and `enforce` refuses on.
    script = (
        "import os, subprocess, sys\n"
        "try:\n"
        f"    os.listdir({home!r})\n"
        f"    sys.exit({_PROBE_HOME_READABLE})\n"
        "except OSError:\n"
        "    pass\n"
        "try:\n"
        "    reachable = subprocess.run(\n"
        "        ['/usr/bin/security', 'list-keychains'],\n"
        "        capture_output=True,\n"
        "    ).returncode == 0\n"
        "except Exception:\n"
        "    reachable = False\n"
        f"sys.exit({_PROBE_KEYCHAIN_REACHABLE} if reachable else 0)\n"
    )
    return [
        executable,
        "-p",
        build_profile(stage, home=home),
        sys.executable,
        "-I",
        "-c",
        script,
    ]


def self_test(*, force: bool = False) -> tuple[bool, str]:
    """Actually establish a boundary once, and see whether it holds.

    ``shutil.which`` answers whether a binary is installed. On a Linux host
    where unprivileged user namespaces or mounts are disabled, ``bwrap`` is
    installed and cannot confine anything — so confinement was reported active,
    the enforce gate let the op proceed, and the real invocation died before the
    helper started. That failure was then classified as an indeterminate remote
    operation: the worst available reading of a host that simply cannot sandbox.

    The verdict is cached, and the key covers the backend binary and the
    interpreter, their mtimes and the home directory — so a configuration or
    environment change invalidates it rather than being papered over by a stale
    success.
    """
    executable = shutil.which(_BWRAP if sys.platform.startswith("linux") else _SEATBELT)
    if not executable:
        binary = _BWRAP if sys.platform.startswith("linux") else _SEATBELT
        return (
            False,
            f"{binary} is not on PATH, so no OS boundary can be built for the "
            f"provider helper on this host; install it, or accept the "
            f"degradation that OPENAI4S_COMPUTE_CONFINEMENT=auto reports",
        )
    key = _self_test_key(executable)
    if not force:
        with _SELF_TEST_LOCK:
            cached = _SELF_TEST.get(key)
        if cached is not None:
            return cached

    verdict: tuple[bool, str]
    backend = (
        "Linux bubblewrap" if sys.platform.startswith("linux") else "macOS Seatbelt"
    )
    try:
        with tempfile.TemporaryDirectory(prefix="openai4s-confine-selftest-") as stage:
            argv = _probe_argv(executable, stage, _canonical(Path.home()))
            completed = subprocess.run(
                argv, capture_output=True, timeout=SELF_TEST_TIMEOUT_S
            )
        if completed.returncode == 0:
            verdict = (True, backend)
        else:
            named = _PROBE_FAILURES.get(completed.returncode)
            if named:
                verdict = (
                    False,
                    f"{backend} ran, but the boundary it established does not "
                    f"hold here: {named}",
                )
            else:
                said = completed.stderr.decode("utf-8", "replace").strip()
                detail = said or f"exit {completed.returncode}"
                linux = sys.platform.startswith("linux")
                if "execvp" in detail:
                    # The profile compiled and applied, and then denied the
                    # interpreter itself — the one way the metadata enumeration
                    # can be wrong. It fails on the layout it did not anticipate
                    # rather than on the machine it was written on, so it has to
                    # say which failure this is: "no boundary" would send
                    # someone looking at sandbox-exec, and the fault is a path.
                    # bwrap says it of a path that its mounts do not show.
                    denies, allowances = (
                        ("built a boundary that hides", "binds and symlinks")
                        if linux
                        else ("applied a profile that denies", "metadata allowances")
                    )
                    verdict = (
                        False,
                        f"{backend} {denies} the "
                        f"interpreter itself, so the helper cannot start: the "
                        f"{allowances} built for this host do not cover "
                        f"every path component the loader walks to reach "
                        f"{sys.executable!r} ({detail})",
                    )
                elif linux and said and "bwrap: " not in said:
                    # bwrap signs what it says, so the interpreter said this: it
                    # was exec'd, and its loader or its startup then failed on
                    # something the home mask hides.
                    verdict = (
                        False,
                        f"{backend} built a boundary in which the interpreter "
                        f"{sys.executable!r} fails, so the helper cannot "
                        f"start: {detail}",
                    )
                else:
                    verdict = (
                        False,
                        f"{backend} is installed but did not establish a "
                        f"filesystem boundary here: {detail}",
                    )
    except subprocess.TimeoutExpired:
        verdict = (
            False,
            f"{backend} did not answer its boundary self-test within "
            f"{SELF_TEST_TIMEOUT_S:.0f}s",
        )
    except Exception as e:  # noqa: BLE001
        # Anything at all. This runs on the path of an ordinary compute
        # operation, and a probe that blows up must degrade the *confinement*
        # answer rather than fail the caller's work — "I could not establish a
        # boundary" is exactly what an unrunnable probe means.
        verdict = (False, f"{backend} could not be started: {type(e).__name__}: {e}")

    with _SELF_TEST_LOCK:
        _SELF_TEST[key] = verdict
    return verdict


def reset_self_test_cache() -> None:
    """Forget every cached verdict. For tests and for configuration changes."""
    with _SELF_TEST_LOCK:
        _SELF_TEST.clear()


def available() -> tuple[bool, str]:
    """Whether a boundary can be established here, and why not when it cannot.

    "Installed" is not "works": this runs the self-test above rather than
    reporting on the presence of a binary.
    """
    if sys.platform == "darwin" or sys.platform.startswith("linux"):
        return self_test()
    return False, f"no confinement backend for platform {sys.platform!r}"


def posture(mode: str) -> dict:
    """The one description of this host's confinement, for every surface.

    Both the runtime status and ``openai4s doctor`` read this. They disagreed
    before: doctor reported, unconditionally, that no OS boundary existed and
    told the user to weaken ``enforce`` to ``auto`` — on a host where the
    boundary was implemented, self-tested and applied.
    """
    normalised = (mode or "auto").strip().lower()
    if normalised == "off":
        return {
            "mode": "off",
            "enforced": False,
            "state": "disabled",
            "backend": None,
            "network_isolated": False,
            "detail": (
                "the provider helper is spawned with no OS boundary by "
                "explicit configuration"
            ),
        }
    ok, reason = available()
    if ok:
        isolated = network_isolated()
        docker = ", except through Docker for the nvidia provider"
        return {
            "mode": normalised,
            "enforced": True,
            "state": "active",
            "backend": reason,
            # Its own field, and never folded into `enforced`. "The helper is
            # confined" is read by most people as "the helper cannot phone
            # home", and the filesystem boundary says nothing about the
            # network — a boundary nobody mentions is one people assume.
            "network_isolated": isolated,
            "detail": (
                f"the provider helper runs under {reason}: writes confined to "
                f"its stage directory and the user's home replaced, so "
                f"credentials, keys and history are not reachable"
                f"{docker if sys.platform == 'darwin' else ''}. The helper "
                f"verifies this from inside before it reads a credential and "
                f"exits without acting if it does not hold. "
                + (
                    "The network is isolated too."
                    if isolated
                    else "The network is NOT isolated: outbound egress is a "
                    "separate capability and it is not enabled, so the helper "
                    "can still reach the internet."
                )
            ),
        }
    return {
        "mode": normalised,
        "enforced": False,
        "state": "unavailable",
        "backend": None,
        "network_isolated": False,
        "detail": (
            f"no OS boundary can be established for the provider helper here: "
            f"{reason}"
        ),
    }


def probe_environment(home: str | os.PathLike[str] | None = None) -> dict[str, str]:
    """What the confined helper needs from the host to verify the boundary.

    The helper checks from inside, and on Linux the filesystem invariant is not
    self-evident: an empty `$HOME` could be an empty home. So the host passes
    the device id of the *real* home, and a differing one inside means the
    tmpfs is in place. Same shape as the netns-inode anchor this replaces —
    the host supplies the value to compare against, because the confined
    process cannot obtain it.
    """
    home_dir = _canonical(home if home is not None else Path.home())
    try:
        return {"OPENAI4S_HOST_HOME_DEV": str(os.stat(home_dir).st_dev)}
    except OSError:
        return {}


def wrap(
    argv: list[str],
    stage: str | os.PathLike[str],
    *,
    read_paths: tuple[str, ...] = (),
    docker: bool = False,
) -> list[str]:
    """Return ``argv`` wrapped in the boundary, or raise if there is none.

    ``docker`` makes a difference on macOS only. The boundary on Linux hides the
    folder of Docker's socket from every helper.
    """
    ok, reason = available()
    if not ok:
        raise ConfinementUnavailable(reason)
    if sys.platform.startswith("linux"):
        executable = shutil.which(_BWRAP)
        if not executable:  # pragma: no cover - available() already checked
            raise ConfinementUnavailable(f"{_BWRAP} is not on PATH")
        return build_bwrap_argv(
            argv, stage, executable=executable, read_paths=read_paths
        )
    executable = shutil.which(_SEATBELT)
    if not executable:  # pragma: no cover - available() already checked
        raise ConfinementUnavailable(f"{_SEATBELT} is not on PATH")
    profile = build_profile(stage, read_paths=read_paths, docker=docker)
    return [executable, "-p", profile, *[str(part) for part in argv]]


__all__ = [
    "ConfinementUnavailable",
    "SELF_TEST_TIMEOUT_S",
    "available",
    "build_bwrap_argv",
    "build_profile",
    "helper_package_dir",
    "network_isolated",
    "posture",
    "probe_environment",
    "reset_self_test_cache",
    "runtime_read_paths",
    "self_test",
    "traversal_metadata_paths",
    "wrap",
]
