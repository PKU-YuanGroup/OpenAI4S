"""Public contract every BYOC provider implements.

A provider shim (``skills/remote-compute-<id>/provider.py``) exports
``PROVIDER = <impl of ByocProvider>``; the resident drives it through exactly
this surface. Kept separate from the resident so a shim can import the contract
without pulling in the hardening/lifecycle machinery.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable, NoReturn, Protocol


class ExecResult(Protocol):
    """A running command inside a sandbox: two byte streams plus a blocking
    ``wait()`` returning the exit code."""

    stdout: Iterable[bytes]
    stderr: Iterable[bytes]

    def wait(self) -> int: ...


class ByocProvider(Protocol):
    """The full provider surface. ``list_dir`` / ``list_volumes`` /
    ``read_file`` are optional — a provider without a browsable persistent
    store simply omits them and the matching op surfaces ``invalid_request``.
    ``sandbox_state`` is optional too. Without it, what fails because the sandbox is
    over looks like any other failure, whatever kind the error has: a job is not
    sent to a new sandbox, and those in the old one stay on record as running until
    a stop of them is confirmed.
    """

    secret_env_prefixes: tuple[str, ...]
    token_scrub_regex: re.Pattern[str]

    def import_and_patch(self) -> None: ...

    def apply_auth(self, creds: dict[str, str]) -> None: ...

    def install_unauth_hook(self, on_expired: Callable[[], NoReturn]) -> None: ...

    def create_sandbox(
        self, spec: dict[str, Any], install_id: str, tags: dict[str, str] | None = None
    ) -> str:
        """Provision a sandbox. ``tags`` are host-built identity tags
        (openai4s-session/openai4s-job/…, already sanitized to the
        provider's tag constraints); implementations that support tagging
        MUST apply them at create time and merge the
        ``openai4s-install-id=install_id`` owner tag LAST so an incoming
        entry can never override ownership."""
        ...

    def exec(
        self,
        sandbox_id: str,
        argv: list[str],
        *,
        stdin: Iterable[bytes] | None = None,
        env: dict[str, str] | None = None,
        timeout: int | None = None,
    ) -> ExecResult: ...

    def list_owned(self, install_id: str) -> list[dict[str, Any]]: ...

    def read_owner(self, sandbox_id: str) -> str | None: ...

    def terminate(self, sandbox_id: str) -> None: ...

    def sandbox_state(self, sandbox_id: str) -> str:
        """``"running"``, ``"stopped"`` or ``"ended"``, on the provider's word. Asked
        only after something in this sandbox failed: an upload, or a look at a job.

        ``"stopped"`` is for one in which nothing runs any more, and that a person can
        start again with all its files. The host sends the next job to a new sandbox,
        and keeps the records of those in the old one open. ``"ended"`` is final, and
        the files are lost: those records are closed.

        Raise ``not_found`` for a sandbox that the provider does not know, as
        everywhere. That proves less than ``"ended"``. It may have been removed. Or the
        provider was asked with other credentials than the ones that created it, or
        another Docker was, and it still runs. Raise anything else without an answer."""
        ...

    def list_dir(
        self, root: str, path: str, *, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """List ``path`` inside the provider's persistent store named ``root``.
        Returns ``[{name, type: "file"|"dir", size, mtime}, ...]``. ``limit``
        caps the entry count so very wide directories don't serialize the full
        iterator through the helper. Providers without a browsable store omit
        this method; ``_op_list_dir`` surfaces that as ``invalid_request``."""
        ...

    def list_volumes(self) -> list[dict[str, Any]]:
        """List the provider's persistent stores. Returns
        ``[{name, created_at}, ...]``. Backs the file browser's landing view
        at ``/``. Optional for the same reason as ``list_dir``."""
        ...

    def read_file(self, root: str, path: str) -> Iterable[bytes]:
        """Stream ``path`` from the provider's persistent store named ``root``
        as a bytes iterator. Backs the file browser's Import and Download
        actions for byoc. Optional for the same reason as ``list_dir``."""
        ...


class ByocError(Exception):
    """A structured provider failure. ``kind`` is one of
    ``BASE_ERROR_KINDS``; anything else is coerced to ``transient`` before it
    reaches the host."""

    #: A ``transient`` failure of ``create_sandbox`` may have left a sandbox
    #: behind, so the host keeps a record of it. A provider that knows better sets
    #: this to False on the error: nothing was started, or it is gone again.
    may_have_started = True

    def __init__(self, kind: str, msg: str = ""):
        self.kind = kind
        self.msg = msg
