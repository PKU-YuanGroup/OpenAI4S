"""Property tests for the failure text that leaves the daemon.

An exception's own words are whatever the raiser put there: a provider's
response body, the argv of a failed spawn, a path under someone's home, a
token. A failure that is stored, exported, shown in Settings or sent back to
the model is described from controlled signals (the exception's type, a
stable code) or, where the agent must know what failed, by a redacted
detail. Each property raises exceptions carrying canaries of each kind and
reads what one sink wrote.

| Bug class | Property | Fixes |
| --- | --- | --- |
| An audit row, a dead worker's result, a probe's detail or a migration report quoted the exception | ``test_a_stored_or_shown_failure_never_quotes_the_exception`` | 999f4325e, abfc5e95e, 15374c105 |
| A failed environment switch quoted the exception into the model's history | ``test_the_model_hears_a_failed_switch_without_its_secrets_homes_or_hosts`` | 1b7d9d3e5 |
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.security.secret_migration import migrate_settings_secrets
from openai4s.server.agent_run import _env_switch_notice
from openai4s.server.cell_run import CellExecutionService, _worker_failure_text
from openai4s.server.errors import public_exception
from openai4s.server.model_profiles import _probe_detail

_MARKER = "canary-Zx9q"
# Built at run time, so the source holds no key-shaped literal.
_SECRETS = (
    "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6",
    "ghp_" + "Q1w2E3r4T5y6U7i8O9p0A1s2D3f4G5h6J7k8",
    "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ6b2UifQ.c2lnbmF0dXJl",
)
_HOMES = ("/Users/zoe-q/.certs/corp-ca.pem", "/home/zoe-q/.ssh/id_ed25519")
_OTHER = ("/srv/lab/runs/spawn.sh --token", "10.4.2.17:8443", "org-Acme-Research-Lab")
_IDENTITY = "zoe-q@lab-gpu-07"
_TYPES = (
    RuntimeError,
    OSError,
    ValueError,
    TimeoutError,
    ConnectionError,
    PermissionError,
)


@st.composite
def _failure(draw) -> tuple[BaseException, list[str]]:
    """An exception whose message carries canaries, and the canaries."""

    parts = [
        _MARKER,
        draw(st.sampled_from(_SECRETS)),
        draw(st.sampled_from(_HOMES)),
        draw(st.sampled_from(_OTHER)),
        _IDENTITY,
    ]
    order = draw(st.permutations(parts))
    glue = draw(st.sampled_from((" ", ": ", "\n", " | ")))
    kind = draw(st.sampled_from(_TYPES))
    return kind(glue.join(order)), parts


def _attempt_row(exc: BaseException) -> str:
    rows: list[Any] = []
    fake = SimpleNamespace(
        ports=SimpleNamespace(finish_attempt=lambda *args: rows.append(args))
    )
    CellExecutionService._finish_attempt(fake, "attempt-1", "failed", exc)  # type: ignore[arg-type]
    return json.dumps(rows)


def _worker_result(exc: BaseException) -> str:
    public, _status = public_exception(
        exc, surface="cell:worker", error_code="kernel_execution_failed"
    )
    return _worker_failure_text(exc, public)


def _probe(exc: BaseException) -> str:
    public, _status = public_exception(
        exc, surface="model_profile:probe", error_code="probe_failed"
    )
    return _probe_detail(exc, public)  # type: ignore[arg-type]


def _migration(exc: BaseException) -> str:
    settings: dict[str, str] = {}

    class _Store:
        def get_setting(self, key: str, default: Any = None) -> Any:
            return settings.get(key, "plaintext-value")

        def set_setting(self, key: str, value: str) -> None:
            settings[key] = value

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise exc

    broker = SimpleNamespace(put=fail, get=fail, describe=fail)
    report = migrate_settings_secrets(_Store(), broker)  # type: ignore[arg-type]
    assert report.failed, "the broker failed but nothing was reported"
    return json.dumps(report.failed)


_SINKS = {
    "attempt_row": _attempt_row,
    "worker_result": _worker_result,
    "probe_detail": _probe,
    "migration_report": _migration,
}


@given(failure=_failure(), sink=st.sampled_from(sorted(_SINKS)))
@example(failure=(RuntimeError(" ".join([_MARKER, _SECRETS[0], _HOMES[0], _OTHER[0], _IDENTITY])), [_MARKER, _SECRETS[0], _HOMES[0], _OTHER[0], _IDENTITY]), sink="attempt_row")
@example(failure=(OSError(" ".join([_MARKER, _SECRETS[1], _HOMES[1], _OTHER[1], _IDENTITY])), [_MARKER, _SECRETS[1], _HOMES[1], _OTHER[1], _IDENTITY]), sink="worker_result")
@example(failure=(ConnectionError(" ".join([_MARKER, _SECRETS[2], _HOMES[0], _OTHER[2], _IDENTITY])), [_MARKER, _SECRETS[2], _HOMES[0], _OTHER[2], _IDENTITY]), sink="probe_detail")
@example(failure=(ValueError(" ".join([_MARKER, _SECRETS[0], _HOMES[1], _OTHER[0], _IDENTITY])), [_MARKER, _SECRETS[0], _HOMES[1], _OTHER[0], _IDENTITY]), sink="migration_report")
def test_a_stored_or_shown_failure_never_quotes_the_exception(failure, sink):
    """A failure that is stored in an exportable row, shown in Settings or put
    in a report is described from the exception's type and a stable code; not
    one word of the exception's message reaches it.

    Generalises: 999f4325e, abfc5e95e, 15374c105
    """

    exc, canaries = failure
    text = _SINKS[sink](exc)
    assert [canary for canary in canaries if canary in text] == [], (sink, text)


@given(failure=_failure())
@example(failure=(RuntimeError(" ".join([_MARKER, _SECRETS[0], _HOMES[0], _OTHER[0], _IDENTITY])), [_MARKER, _SECRETS[0], _HOMES[0], _OTHER[0], _IDENTITY]))
def test_the_model_hears_a_failed_switch_without_its_secrets_homes_or_hosts(failure):
    """The notice a failed environment switch puts in the model's history names
    the exception's type and a redacted detail: never a credential, a path
    under another account's home, or a user@host.

    Generalises: 1b7d9d3e5
    """

    exc, canaries = failure
    notice = _env_switch_notice(exc)
    assert type(exc).__name__ in notice, notice
    secret, home = canaries[1], canaries[2]
    assert secret not in notice and secret.split()[-1] not in notice, notice
    assert "zoe-q" not in notice, notice
