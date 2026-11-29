"""Find OpenMHS for OpenAI4S, so nobody has to set ``PYTHONPATH`` by hand.

OpenMHS (https://mhs.openai4s.org) ships two source packages OpenAI4S uses: the
SDK ``mhs`` (``MHS/sdk/src``) and the reference host ``openai4s_mhs``
(``integration/openai4s``), plus the driver packages of the device market
(``MHS/drivers``).  This module looks for an OpenMHS checkout, in order:

1. ``$OPENAI4S_OPENMHS`` (an explicit checkout; ``off`` disables discovery);
2. the ``third_party/OpenMHS`` git submodule of an OpenAI4S source checkout
   (``git clone --recursive`` or ``git submodule update --init``);
3. ``<data dir>/openmhs``, where :func:`fetch` clones the pinned commit with
   git for installations without the submodule (``openai4s lab setup``).

:func:`bootstrap` puts the checkout's two source directories on ``sys.path``
and on ``PYTHONPATH`` (so connector and endpoint child processes see them too).
It never imports OpenMHS, never touches the network and is a no-op when the
packages are already importable from elsewhere (an explicit ``PYTHONPATH`` or
an installed distribution wins).
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

#: The OpenMHS commit this OpenAI4S version is tested with (the submodule gitlink).
PINNED_REF = "92ddf0b15179fb24ee63c4b5ddc3f9e11b2ab089"
REPO_URL = "https://github.com/PKU-YuanGroup/OpenMHS"
SUBMODULE = Path("third_party") / "OpenMHS"
_SDK = Path("MHS") / "sdk" / "src"
_HOST = Path("integration") / "openai4s"


def _data_base() -> Path:
    data = os.environ.get("OPENAI4S_DATA_DIR", "").strip()
    return Path(data).expanduser() if data else Path.home() / ".openai4s"


def repo_root() -> Path:
    """The directory holding the ``openai4s`` package (an OpenAI4S checkout root in a source tree)."""
    return Path(__file__).resolve().parents[2]


def is_checkout(path: Path) -> bool:
    return (path / _SDK / "mhs" / "__init__.py").is_file() and (
        path / _HOST / "openai4s_mhs" / "__init__.py"
    ).is_file()


def disabled() -> bool:
    """``OPENAI4S_OPENMHS=off`` turns discovery off (the core then runs exactly as without OpenMHS)."""
    return os.environ.get("OPENAI4S_OPENMHS", "").strip().lower() in (
        "off",
        "0",
        "none",
        "false",
    )


def candidates() -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    if disabled():
        return found
    explicit = os.environ.get("OPENAI4S_OPENMHS", "").strip()
    if explicit:
        found.append(("OPENAI4S_OPENMHS", Path(explicit).expanduser()))
    found.append(("submodule", repo_root() / SUBMODULE))
    found.append(("downloaded", _data_base() / "openmhs"))
    return found


def find_checkout() -> tuple[str, Path] | None:
    for source, path in candidates():
        if is_checkout(path):
            return source, path.resolve()
    return None


def source_paths(checkout: Path) -> list[Path]:
    return [checkout / _SDK, checkout / _HOST]


def _importable(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def lab_settings_path() -> Path:
    data = os.environ.get("OPENAI4S_MHS_LAB_DIR", "").strip()
    base = Path(data).expanduser() if data else _data_base() / "mhs-lab"
    return base / "mhs.json"


def bootstrap() -> Path | None:
    """Make an OpenMHS checkout importable for this process and its children; return it (or ``None``).

    Also points ``MHS_CONFIG`` at the lab's settings when the operator has set
    up the lab and has no settings document of their own, so the native
    ``mhs_*`` tools reach the lab without an environment variable.
    """
    found = None
    if disabled():
        return None
    if not (_importable("mhs") and _importable("openai4s_mhs")):
        located = find_checkout()
        if located is not None:
            found = located[1]
            paths = [str(p) for p in source_paths(found)]
            # Appended, not prepended: ``integration/openai4s`` also holds a ``tests``
            # package, which must not shadow the host application's own.
            for entry in paths:
                if entry not in sys.path:
                    sys.path.append(entry)
            current = [
                p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p
            ]
            os.environ["PYTHONPATH"] = os.pathsep.join(
                paths + [p for p in current if p not in paths]
            )
            importlib.invalidate_caches()
    if not os.environ.get("MHS_CONFIG"):
        own = _data_base() / "mhs.json"
        lab = lab_settings_path()
        if not own.exists() and lab.exists():
            os.environ["MHS_CONFIG"] = str(lab)
    return found


def _git() -> str | None:
    return shutil.which("git")


def _is_commit(ref: str) -> bool:
    """True for a full commit id. ``git clone --branch`` cannot fetch one."""
    return len(ref) == 40 and all(c in "0123456789abcdef" for c in ref)


def _archive_url(ref: str) -> str:
    """A tarball of ``ref``: a commit archive, or a tag archive for any other ref."""
    if _is_commit(ref):
        return f"{REPO_URL}/archive/{ref}.tar.gz"
    return f"{REPO_URL}/archive/refs/tags/{ref}.tar.gz"


def _git_run(git: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed public repository, pinned ref
        [git, *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _clone(git: str, ref: str, target: Path) -> subprocess.CompletedProcess[str]:
    """Shallow-fetch ``ref`` into ``target``.

    A 40-hex ref is a commit. ``git clone --branch`` rejects a raw commit, so
    that path is ``git init``, one fetch of the commit, and a detached
    checkout. Any other ref is a tag or a branch.
    """
    if _is_commit(ref):
        target.mkdir(parents=True, exist_ok=True)
        steps = (
            ["init", "--quiet", str(target)],
            ["-C", str(target), "remote", "add", "origin", REPO_URL + ".git"],
            ["-C", str(target), "fetch", "--quiet", "--depth", "1", "origin", ref],
            ["-C", str(target), "checkout", "--quiet", "--detach", "FETCH_HEAD"],
        )
        result = _git_run(git, steps[0])
        for step in steps[1:]:
            if result.returncode != 0:
                return result
            result = _git_run(git, step)
        return result
    return _git_run(
        git,
        [
            "clone",
            "--quiet",
            "--depth",
            "1",
            "--branch",
            ref,
            REPO_URL + ".git",
            str(target),
        ],
    )


def _at_ref(path: Path, ref: str) -> bool:
    """True when ``path`` is already ``ref``.

    No git means a download cannot replace the tree either, so the checkout is
    kept. A tree git cannot read (an unpacked archive) is not ``ref``.
    """
    git = _git()
    if git is None:
        return True
    head = _git_run(git, ["-C", str(path), "rev-parse", "HEAD"])
    if head.returncode != 0:
        return False
    head_id = head.stdout.strip().lower()
    if _is_commit(ref):
        return head_id == ref.lower()
    resolved = _git_run(git, ["-C", str(path), "rev-parse", f"{ref}^{{commit}}"])
    if resolved.returncode != 0:
        return False
    return head_id == resolved.stdout.strip().lower()


def _replace_checkout(git: str, ref: str, target: Path) -> Path:
    """Clone ``ref`` beside ``target`` and swap it in only after the clone is a checkout.

    A failed download leaves the previous tree in place.
    """
    staging = target.with_name(target.name + ".partial")
    backup = target.with_name(target.name + ".previous")
    if staging.exists():
        shutil.rmtree(staging)
    result = _clone(git, ref, staging)
    if result.returncode != 0 or not is_checkout(staging):
        shutil.rmtree(staging, ignore_errors=True)
        raise RuntimeError(
            f"could not download OpenMHS {ref}: {result.stderr.strip()[:300] or 'git clone failed'}"
        )
    if backup.exists():
        shutil.rmtree(backup)
    os.replace(target, backup)
    try:
        os.replace(staging, target)
    except OSError:
        os.replace(backup, target)
        shutil.rmtree(staging, ignore_errors=True)
        raise
    shutil.rmtree(backup, ignore_errors=True)
    return target


def fetch(
    ref: str = PINNED_REF, dest: Path | None = None, *, quiet: bool = False
) -> Path:
    """Clone the pinned OpenMHS commit into ``<data dir>/openmhs`` (shallow).

    A checkout already at ``ref`` is kept. Any other checkout at ``dest`` is
    replaced, so ``lab setup`` moves a previous download onto this pin.
    """
    target = Path(dest) if dest is not None else _data_base() / "openmhs"
    replacing = is_checkout(target)
    if replacing and _at_ref(target, ref):
        return target
    if not replacing and target.exists() and any(target.iterdir()):
        raise RuntimeError(
            f"{target} exists but is not an OpenMHS checkout; move it away and retry"
        )
    git = _git()
    if git is None:
        raise RuntimeError(
            f"git is needed to download OpenMHS {ref}. Install git, or download "
            f"{_archive_url(ref)}, unpack it and set OPENAI4S_OPENMHS to that directory."
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    if not quiet:
        print(
            f"· downloading OpenMHS {ref} (about 35 MB to download, about 150 MB "
            f"on disk) into {target} …",
            file=sys.stderr,
            flush=True,
        )
    if replacing:
        return _replace_checkout(git, ref, target)
    result = _clone(git, ref, target)
    if result.returncode != 0 or not is_checkout(target):
        shutil.rmtree(target, ignore_errors=True)
        raise RuntimeError(
            f"could not download OpenMHS {ref}: {result.stderr.strip()[:300] or 'git clone failed'}"
        )
    return target


def ensure(*, download: bool = True, quiet: bool = False) -> Path:
    """Find (or, if allowed, download) OpenMHS and bootstrap it; raise with a fix when impossible.

    The copy ``lab setup`` downloaded is replaced when it is not the pinned
    commit. An explicit checkout or the submodule is left alone.
    """
    located = find_checkout()
    if (
        download
        and located is not None
        and located[0] == "downloaded"
        and not _at_ref(located[1], PINNED_REF)
    ):
        located = None
    if located is None:
        if not download:
            raise RuntimeError(
                "OpenMHS is not available. In an OpenAI4S source checkout run "
                "`git submodule update --init third_party/OpenMHS`; otherwise run `openai4s lab setup`."
            )
        fetch(quiet=quiet)
    checkout = bootstrap() or (find_checkout() or ("", None))[1]
    if not (_importable("mhs") and _importable("openai4s_mhs")):
        raise RuntimeError(
            "OpenMHS was found but its packages are not importable; see `openai4s lab setup`"
        )
    return Path(checkout) if checkout else Path(".")


def describe() -> dict[str, Any]:
    located = find_checkout()
    info: dict[str, Any] = {
        "pinned_ref": PINNED_REF,
        "checkout": str(located[1]) if located else None,
        "source": located[0] if located else None,
        # Discovery off means unavailable, whatever this process happens to import.
        "importable": not disabled()
        and _importable("mhs")
        and _importable("openai4s_mhs"),
        "searched": [str(p) for _s, p in candidates()],
    }
    if info["importable"]:
        try:
            import mhs  # type: ignore

            info["sdk_version"] = getattr(mhs, "__version__", None)
            info["sdk_path"] = str(Path(mhs.__file__).resolve().parent)
        except Exception as exc:  # noqa: BLE001 - reported, never hidden
            info["error"] = f"{type(exc).__name__}: {exc}"
    return info


__all__ = [
    "PINNED_REF",
    "REPO_URL",
    "bootstrap",
    "describe",
    "ensure",
    "fetch",
    "find_checkout",
    "is_checkout",
]
