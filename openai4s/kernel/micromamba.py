"""A checksum-pinned micromamba for machines with no conda-family tool.

Building the managed environments needs a package manager, and the product
used to depend on whatever micromamba / mamba / conda happened to be on
``PATH`` -- the macOS app's own README told people to install one first. When
none is there, the provisioning job (:mod:`openai4s.kernel.env_provision`)
now fetches the official static micromamba binary for this platform into
``<data_dir>/bin/micromamba``.

The rule is that no byte is executed before it is proven to be the published
release:

* the SHA-256 of each platform's binary is pinned below, copied from the
  ``.sha256`` files published beside the release assets (release
  ``2.10.0-0`` of ``mamba-org/micromamba-releases``);
* a download is streamed into a temporary name, hashed as it arrives, and
  capped at the published size -- it only becomes executable and only moves
  into place when the digest matches;
* an existing ``<data_dir>/bin/micromamba`` is re-hashed every time it is
  about to be used, so a file replaced after the fact is never run: it is
  removed and fetched again, and a mismatching download is deleted and
  refused (``checksum_mismatch``).

``OPENAI4S_MICROMAMBA=<path>`` names an operator's own binary instead (it is
the operator's choice, so it is not hashed), and ``OPENAI4S_NO_BOOTSTRAP=1``
turns the download off. Bumping the release means replacing the tag and the
four digests together.
"""

from __future__ import annotations

import hashlib
import os
import platform
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping

#: The pinned release of github.com/mamba-org/micromamba-releases.
RELEASE_TAG = "2.10.0-0"
RELEASE_URL = (
    "https://github.com/mamba-org/micromamba-releases/releases/download/"
    "{tag}/micromamba-{platform}"
)

#: platform -> (sha256 of the raw binary, its size in bytes), from the
#: published ``micromamba-<platform>.sha256`` files of :data:`RELEASE_TAG`.
PINNED: Mapping[str, tuple[str, int]] = {
    "linux-64": (
        "701f39c06f8e6a670a0e186c8479b9e5c0502a2f0cda6cef65d83bdd2875e8bd",
        19028608,
    ),
    "linux-aarch64": (
        "3bb56786e21b9b24024f599fe9185b4a59dc3f9f59937a42311ee583adbbb23c",
        23067984,
    ),
    "osx-64": (
        "8421462a1ef1df9f7acd114f9e2a24c1332ce4f4e29f44465b4acb44e2755172",
        17501440,
    ),
    "osx-arm64": (
        "c547639f5caf742236641c362746abb4a3505774753ecd08fe341643670c4c01",
        15635200,
    ),
}

OVERRIDE_ENV = "OPENAI4S_MICROMAMBA"
NO_BOOTSTRAP_ENV = "OPENAI4S_NO_BOOTSTRAP"

ERR_BOOTSTRAP = "bootstrap_failed"
ERR_CHECKSUM = "checksum_mismatch"
ERR_DISABLED = "bootstrap_disabled"
ERR_PLATFORM = "unsupported_platform"
ERR_OVERRIDE = "override_invalid"

_CHUNK = 1024 * 1024
_TIMEOUT_S = 60.0


class BootstrapError(RuntimeError):
    """micromamba could not be provided; ``code`` says why."""

    def __init__(self, message: str, *, code: str = ERR_BOOTSTRAP) -> None:
        super().__init__(message)
        self.code = code


def platform_key(system: str | None = None, machine: str | None = None) -> str | None:
    """The release's platform name for this machine, or None if unsupported."""
    system = (system or platform.system()).lower()
    machine = (machine or platform.machine()).lower()
    if system == "darwin":
        return "osx-arm64" if machine in ("arm64", "aarch64") else "osx-64"
    if system == "linux":
        if machine in ("x86_64", "amd64"):
            return "linux-64"
        if machine in ("aarch64", "arm64"):
            return "linux-aarch64"
    return None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def target_path(data_dir: str | os.PathLike[str]) -> Path:
    return Path(data_dir) / "bin" / "micromamba"


def bootstrap_disabled() -> bool:
    return os.environ.get(NO_BOOTSTRAP_ENV, "").strip() == "1"


def override_path() -> str | None:
    """``OPENAI4S_MICROMAMBA`` when it names an executable file."""
    value = os.environ.get(OVERRIDE_ENV, "").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_file() or not os.access(path, os.X_OK):
        raise BootstrapError(
            f"{OVERRIDE_ENV} does not name an executable file", code=ERR_OVERRIDE
        )
    return str(path)


def _opener(proxy: str | None) -> Callable[..., Any]:
    """An opener that verifies TLS like every other client (``tls_trust``),
    through the proxy Settings -> Network names when there is one."""
    from openai4s import tls_trust

    handlers: list[Any] = [tls_trust.https_handler()]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers).open


def ensure_micromamba(
    data_dir: str | os.PathLike[str],
    *,
    platform_name: str | None = None,
    pinned: Mapping[str, tuple[str, int]] = PINNED,
    url_template: str = RELEASE_URL,
    tag: str = RELEASE_TAG,
    proxy: str | None = None,
    opener: Callable[..., Any] | None = None,
    log: Callable[[str], None] | None = None,
) -> Path:
    """A verified ``<data_dir>/bin/micromamba``, downloading it if needed.

    Raises :class:`BootstrapError` rather than return anything unverified.
    """
    say = log or (lambda _line: None)
    key = platform_name or platform_key()
    if key is None or key not in pinned:
        raise BootstrapError(
            f"no pinned micromamba for this platform "
            f"({platform.system()} {platform.machine()})",
            code=ERR_PLATFORM,
        )
    expected, size = pinned[key]
    target = target_path(data_dir)
    if target.is_symlink():
        # Never follow a link someone put where our binary goes.
        target.unlink()
    elif target.is_file():
        if sha256_file(target) == expected:
            return target
        say(
            "micromamba in the data folder does not match its pinned checksum; replacing it"
        )
        target.unlink()

    url = url_template.format(tag=tag, platform=key)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f".micromamba.download-{uuid.uuid4().hex[:8]}")
    say(f"downloading micromamba {tag} ({key})")
    digest = hashlib.sha256()
    received = 0
    try:
        response = (opener or _opener(proxy))(url, timeout=_TIMEOUT_S)
        try:
            with open(partial, "wb") as out:
                while True:
                    chunk = response.read(_CHUNK)
                    if not chunk:
                        break
                    received += len(chunk)
                    if received > size:
                        raise BootstrapError(
                            "the micromamba download is larger than the published "
                            "release; refusing it",
                            code=ERR_CHECKSUM,
                        )
                    digest.update(chunk)
                    out.write(chunk)
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
    except BootstrapError:
        partial.unlink(missing_ok=True)
        raise
    except Exception as exc:  # noqa: BLE001 - any transport failure is reported
        partial.unlink(missing_ok=True)
        raise BootstrapError(
            f"could not download micromamba: {type(exc).__name__}: {exc}",
            code=ERR_BOOTSTRAP,
        ) from exc
    actual = digest.hexdigest()
    if actual != expected:
        partial.unlink(missing_ok=True)
        raise BootstrapError(
            f"the downloaded micromamba's SHA-256 ({actual[:16]}…) does not match "
            f"the pinned {expected[:16]}… for {key}; it was deleted, not run",
            code=ERR_CHECKSUM,
        )
    # Executable only now that it is proven, then moved into place atomically.
    os.chmod(partial, 0o755)
    os.replace(partial, target)
    say(f"micromamba {tag} verified (sha256 {expected[:16]}…)")
    return target


__all__ = [
    "BootstrapError",
    "ERR_BOOTSTRAP",
    "ERR_CHECKSUM",
    "ERR_DISABLED",
    "ERR_OVERRIDE",
    "ERR_PLATFORM",
    "NO_BOOTSTRAP_ENV",
    "OVERRIDE_ENV",
    "PINNED",
    "RELEASE_TAG",
    "RELEASE_URL",
    "bootstrap_disabled",
    "ensure_micromamba",
    "override_path",
    "platform_key",
    "sha256_file",
    "target_path",
]
